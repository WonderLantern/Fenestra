"""Native RTOS register, translation, DRAM monitor, and binary loader over Fenestra PTP.

Native command, eight-integer-argument call, and uploaded custom AArch64 binary
jobs (op=9) run on a dedicated RTOS task. Custom debug/trace binaries replace
hardcoded firmware trace hooks when needed. Cancellation does not kill arbitrary
native code.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import time
import zlib
from ptp_client import Client

BIN_MAX_BYTES = 16 * 1024 * 1024
OUTPUT_MAX_BYTES = 65536
COMMAND_MAX_BYTES = 2047


class RtosDebug:
    def __init__(self, client):self.client=client
    def _max_rw(self):return max(1,getattr(self.client,'payload_limit',1024)-16)
    def _max_out(self):return max(1,getattr(self.client,'payload_limit',1024))
    def request(self, op, data=b''):return self.client.query(7,struct.pack('<I',op)+data)
    def registers(self):
        raw=self.request(0)
        if len(raw)!=96 or raw[:8]!=b'FXT1\x01\0\0\0':raise ValueError('RTOS monitor schema')
        caps,=struct.unpack_from('<I',raw,8)
        names=('CurrentEL','DAIF','TTBR0_EL1','TTBR1_EL1','TCR_EL1','MAIR_EL1','VBAR_EL1',
               'TPIDRRO_EL0','CNTPCT_EL0','CNTFRQ_EL0')
        out=dict(zip(names,(f'0x{x:x}' for x in struct.unpack_from('<10Q',raw,16))))
        out['capabilities']=caps
        out['binary_loader']=bool(caps&64)
        out['recoverable']=bool(caps&128)
        return out
    def translate(self,address,write=False):
        par=struct.unpack('<Q',self.request(1,struct.pack('<QI',address,int(write))))[0]
        return dict(par=f'0x{par:016x}',fault=bool(par&1),physical=None if par&1 else
                    f'0x{(par&0x0000fffffffff000)|(address&4095):x}',attribute=par>>56)
    def read(self,address,count):
        limit=self._max_rw()
        if not 1<=count<=limit:raise ValueError(f'read count 1..{limit}')
        if not 0<=address<=(1<<64)-count:raise ValueError('uint64 address range required')
        raw=self.request(2,struct.pack('<QI',address,count))
        if len(raw)!=count:raise ValueError('short native RAM read')
        return raw
    def write(self,address,data):
        limit=self._max_rw()
        if not 1<=len(data)<=limit:raise ValueError(f'write count 1..{limit}')
        if not 0<=address<=(1<<64)-len(data):raise ValueError('uint64 address range required')
        written=struct.unpack('<I',self.request(3,struct.pack('<QI',address,len(data))+data))[0]
        if written!=len(data):raise ValueError('short native RAM write')
        return written

    def dump(self,address,length,output):
        if not 0<=address<1<<64 or not 0<length<=(1<<64)-address:
            raise ValueError('uint64 address/length required')
        digest=hashlib.sha256();offset=0;chunk=self._max_rw()
        with Path(output).open('xb') as stream:
            while offset<length:
                try:data=self.read(address+offset,min(chunk,length-offset))
                except Exception as exc:
                    exc.add_note(f'RTOS dump stopped at +0x{offset:x}; partial output retained')
                    raise
                stream.write(data);digest.update(data);offset+=len(data)
        return dict(address=hex(address),bytes=offset,sha256=digest.hexdigest(),
                    output=str(Path(output).resolve()),atomic_snapshot=False)

    def job_status(self):
        raw=self.request(4)
        if len(raw)!=64 or raw[:8]!=b'FXS1\x01\0\0\0':raise ValueError('RTOS job schema')
        caps,phase,job,task=struct.unpack_from('<4I',raw,8)
        if phase>5:raise ValueError('unknown RTOS job phase')
        result,produced,dropped,session,generation,closed,timeout,kind=struct.unpack_from('<QIIQ4I',raw,24)
        if produced>OUTPUT_MAX_BYTES or kind>2 or closed>1:raise ValueError('RTOS job bounds')
        return dict(capabilities=caps,phase=phase,state=('idle','queued','running','done','expired','revoked')[phase],
                    job=job,task=task,result=result if phase==3 and kind in (1,2) else None,
                    produced=produced,dropped=dropped,session=session,generation=generation,
                    restart_required=bool(closed),timeout_ms=timeout,kind=kind)

    def submit_command(self,line,timeout_ms=5000):
        raw=line.encode('utf-8')
        if not 1<=len(raw)<=COMMAND_MAX_BYTES:raise ValueError(f'command payload maximum {COMMAND_MAX_BYTES} bytes')
        return self._submit(0,raw,timeout_ms)

    def submit_call(self,address,args=(),timeout_ms=5000):
        args=tuple(args)
        if len(args)>8 or any(not 0<=x<1<<64 for x in args):raise ValueError('up to8 uint64 arguments required')
        return self._submit(1,struct.pack('<9Q',address,*(args+(0,)*(8-len(args)))),timeout_ms)

    def submit_call_ext(self,address,frame_bytes,timeout_ms=5000):
        if not 0<=address<1<<64 or not 0<=timeout_ms<1<<32 or len(frame_bytes)!=560:
            raise ValueError('valid address, uint32 timeout, and 560-byte FxNativeCallFrame required')
        raw=self.request(11,struct.pack('<QI',address,timeout_ms)+bytes(frame_bytes))
        if len(raw)!=4 or not (job:=struct.unpack('<I',raw)[0]):raise ValueError('RTOS job identifier')
        return job

    def call_ext_result(self,job):
        if not 0<job<1<<32:raise ValueError('RTOS job identifier')
        raw=self.request(12,struct.pack('<I',job))
        if len(raw)!=80:raise ValueError('RTOS extended result schema')
        r0,r1,v0,v1,v2,v3=struct.unpack('<QQ16s16s16s16s',raw)
        return dict(result=(r0,r1),vector_results=(v0,v1,v2,v3))

    def recover(self):
        """Recover revoked/closed state without reboot when worker task is not inside native code."""
        if self.request(10):raise ValueError('RTOS recover schema')

    def _submit(self,kind,data,timeout_ms):
        if not 0<=timeout_ms<1<<32:raise ValueError('uint32 timeout required')
        # Client.query retains an uncertain request; it must never be replayed
        # with a new FXP2 identity after a transport error.
        raw=self.request(5,struct.pack('<II',kind,timeout_ms)+data)
        if len(raw)!=4 or not (job:=struct.unpack('<I',raw)[0]):raise ValueError('RTOS job identifier')
        return job

    def read_output(self,job,offset,count):
        max_out=self._max_out()
        if not 0<job<1<<32 or not 0<=offset<=OUTPUT_MAX_BYTES or not 1<=count<=max_out or offset+count>OUTPUT_MAX_BYTES:
            raise ValueError('RTOS output bounds')
        raw=self.request(6,struct.pack('<III',job,offset,count))
        if len(raw)!=count:raise ValueError('short RTOS output')
        return raw

    def acknowledge(self,job):
        if not 0<job<1<<32:raise ValueError('RTOS job identifier')
        if self.request(7,struct.pack('<I',job)):raise ValueError('RTOS acknowledge schema')

    def cancel(self,job):
        if not 0<job<1<<32:raise ValueError('RTOS job identifier')
        if self.request(8,struct.pack('<I',job)):raise ValueError('RTOS cancel schema')

    def bin_info(self):
        raw=self.request(9,struct.pack('<I',0))
        if len(raw)<16:raise ValueError('RTOS binary info schema')
        max_slots,max_bytes,page_bytes,active=struct.unpack_from('<4I',raw,0)
        if len(raw)!=16+max_slots*24:raise ValueError('RTOS binary slot table length')
        states=('empty','rw','rx','dirty')
        slots=[]
        for i in range(max_slots):
            addr,span,size,st,_=struct.unpack_from('<Q4I',raw,16+i*24)
            slots.append(dict(slot=i,address=f'0x{addr:x}' if addr else None,
                              span=span,bytes=size,state=states[st] if st<len(states) else str(st)))
        return dict(max_slots=max_slots,max_bytes=max_bytes,page_bytes=page_bytes,
                    active=active,slots=slots)

    def bin_alloc(self,size):
        if not 1<=size<=BIN_MAX_BYTES:raise ValueError(f'binary size must be 1..{BIN_MAX_BYTES}')
        raw=self.request(9,struct.pack('<II',1,size))
        if len(raw)!=16:raise ValueError('RTOS binary alloc schema')
        slot,span,address=struct.unpack('<IIQ',raw)
        return dict(slot=slot,span=span,address=address)

    def bin_prepare(self,slot,crc32=None,writable=False):
        if not 0<=slot<1<<32:raise ValueError('uint32 slot required')
        flags=(1 if crc32 is not None else 0)|(2 if writable else 0)
        want=0 if crc32 is None else (crc32&0xffffffff)
        raw=self.request(9,struct.pack('<IIII',2,slot,flags,want))
        if len(raw)!=16:raise ValueError('RTOS binary prepare schema')
        address,size,actual_crc=struct.unpack('<QII',raw)
        return dict(slot=slot,address=address,bytes=size,crc32=f'0x{actual_crc:08x}')

    def bin_free(self,slot):
        if not 0<=slot<1<<32:raise ValueError('uint32 slot required')
        if self.request(9,struct.pack('<II',3,slot)):raise ValueError('RTOS binary free schema')

    def load_exec(self,image,entry_offset=0,args=(),timeout_ms=5000,keep=False,writable=False,stream=None):
        """Allocate executable DDR, upload raw AArch64 binary, verify CRC-32, run, optionally free."""
        if not 4<=len(image)<=BIN_MAX_BYTES:
            raise ValueError(f'binary image must be 4..{BIN_MAX_BYTES} bytes')
        if entry_offset%4 or not 0<=entry_offset<=len(image)-4:
            raise ValueError('invalid 4-byte-aligned entry offset')
        alloc=self.bin_alloc(len(image))
        slot,addr=alloc['slot'],alloc['address']
        freed=False
        submitted=False
        try:
            chunk=self._max_rw()
            for off in range(0,len(image),chunk):
                self.write(addr+off,image[off:off+chunk])
            crc=zlib.crc32(image)&0xffffffff
            prep=self.bin_prepare(slot,crc32=crc,writable=writable)
            job=self.submit_call(addr+entry_offset,args,timeout_ms)
            submitted=True
            res=self.wait_job(job,timeout=timeout_ms/1000+2 if timeout_ms else 0,stream=stream)
            if res['phase']==3:
                self.acknowledge(job)
                if not keep:
                    self.bin_free(slot)
                    freed=True
            res['slot']=slot
            res['address']=f'0x{addr:x}'
            res['entry']=f'0x{addr+entry_offset:x}'
            res['bytes']=len(image)
            res['crc32']=prep['crc32']
            res['retained']=not freed
            return res
        except Exception:
            if not keep and not freed and not submitted:
                try:self.bin_free(slot)
                except Exception:pass
            raise

    def wait_job(self,job,timeout=32.0,stream=None):
        if timeout<0:raise ValueError('negative host wait')
        end=time.monotonic()+timeout if timeout else None;offset=0;output=bytearray()
        while True:
            status=self.job_status()
            if status['job']!=job:
                raise ValueError(f"RTOS job identity mismatch: expected {job}, observed {status['job']}")
            if status['produced']<offset:raise ValueError('RTOS output cursor regressed')
            while offset<status['produced']:
                data=self.read_output(job,offset,min(self._max_out(),status['produced']-offset))
                offset+=len(data);output.extend(data)
                if stream is not None:stream(data)
            if status['phase'] in (3,4,5):
                return dict(**status,output=bytes(output))
            if end is not None and time.monotonic()>=end:
                raise TimeoutError(f'RTOS job{job} wait expired; job/output retained, no replay or force-kill')
            time.sleep(0.02)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['registers','translate','read','write','dump','status','execute','shell','call','ack','cancel','recover','load-exec','bin-list','bin-free'])
    p.add_argument('--serial',help='select Nikon camera by USB/WPD serial number')
    p.add_argument('--device-index',type=int,help='select Nikon camera by 0-based device index')
    p.add_argument('--detach-kernel-driver',action='store_true',help='explicitly detach Linux kernel USB driver')
    p.add_argument('--address',type=lambda v:int(v,0))
    p.add_argument('--count',type=lambda v:int(v,0),default=256)
    p.add_argument('--hex')
    p.add_argument('--binary',type=Path,help='flat position-independent AArch64 binary for load-exec')
    p.add_argument('--entry-offset',type=lambda v:int(v,0),default=0)
    p.add_argument('--keep',action='store_true',help='retain loaded binary slot after execution returns')
    p.add_argument('--writable',action='store_true',help='map staged binary RWX instead of default RX')
    p.add_argument('--slot',type=int,help='staged binary slot index for bin-free')
    p.add_argument('--output',type=Path)
    p.add_argument('--write-translation',action='store_true')
    p.add_argument('--line',help='native RTOS command, e.g. echo Fenestra')
    p.add_argument('--arg',type=lambda v:int(v,0),action='append',default=[])
    p.add_argument('--timeout-ms',type=int,default=5000)
    p.add_argument('--job',type=lambda v:int(v,0))
    a=p.parse_args()
    if a.command in ('translate','read','write','dump','call') and (a.address is None or not 0<=a.address<1<<64):p.error('uint64 --address required')
    if a.command=='execute' and not a.line:p.error('execute requires --line')
    if a.command in ('ack','cancel') and (a.job is None or not 0<a.job<1<<32):p.error('ack/cancel requires uint32 --job')
    if a.command=='load-exec' and not a.binary:p.error('load-exec requires --binary')
    if a.command=='bin-free' and a.slot is None:p.error('bin-free requires --slot')
    if not 0<=a.timeout_ms<1<<32:p.error('uint32 timeout required; 0 waits without a host deadline')
    if a.command=='write' and not a.hex:p.error('write requires --hex')
    if a.output and (a.output.exists() or a.output.is_symlink()):p.error('output already exists')
    if a.output and a.command not in ('read','dump'):p.error('--output requires read/dump')
    if a.command=='dump' and a.output is None:p.error('dump requires --output')
    if a.command in ('read','dump'):
        limit=(262144-16) if a.command=='read' else (1<<64)-a.address
        if not 1<=a.count<=limit or a.address+a.count>1<<64:p.error('invalid bounded read range')
    data=b''
    if a.command=='write':
        try:data=bytes.fromhex(a.hex)
        except ValueError:p.error('invalid --hex')
        if not 1<=len(data)<=(262144-16) or a.address+len(data)>1<<64:p.error('invalid bounded write range')
    from ptp_transport import open_transport
    with open_transport(serial=a.serial,device_index=a.device_index,
                        detach_kernel_driver=a.detach_kernel_driver) as transport:
        client=Client(transport);client.hello();debug=RtosDebug(client)
        if a.command=='registers':result=debug.registers()
        elif a.command=='status':result=debug.job_status()
        elif a.command=='recover':debug.recover();result=debug.job_status()
        elif a.command=='bin-list':result=debug.bin_info()
        elif a.command=='bin-free':debug.bin_free(a.slot);result=dict(freed=a.slot)
        elif a.command=='load-exec':
            image=a.binary.read_bytes()
            result=debug.load_exec(image,entry_offset=a.entry_offset,args=a.arg,
                timeout_ms=a.timeout_ms,keep=a.keep,writable=a.writable,
                stream=lambda chunk:print(chunk.decode('utf-8',errors='replace'),end='',flush=True))
            result.pop('output',None)
        elif a.command=='ack':debug.acknowledge(a.job);result=dict(acknowledged=a.job)
        elif a.command=='cancel':debug.cancel(a.job);result=debug.job_status()
        elif a.command in ('execute','call','shell'):
            def run(line=None):
                job=debug.submit_call(a.address,a.arg,a.timeout_ms) if a.command=='call' else debug.submit_command(line,a.timeout_ms)
                result=debug.wait_job(job,timeout=a.timeout_ms/1000+2 if a.timeout_ms else 0,
                    stream=lambda data:print(data.decode('utf-8',errors='replace'),end='',flush=True))
                result.pop('output')
                if result['phase']==3:debug.acknowledge(job)
                return result
            if a.command=='shell':
                while True:
                    try:line=input('RTOS> ')
                    except (EOFError,KeyboardInterrupt):break
                    if line.strip() in ('exit','quit'):break
                    if not line.strip():continue
                    result=run(line);print('\n'+json.dumps(result))
                    if result['restart_required']:break
                return
            result=run(a.line)
        elif a.command=='translate':result=debug.translate(a.address,a.write_translation)
        elif a.command=='dump':result=debug.dump(a.address,a.count,a.output)
        elif a.command=='read':
            data=debug.read(a.address,a.count)
            if a.output:
                with a.output.open('xb') as f:f.write(data)
                result=dict(output=str(a.output.resolve()),bytes=len(data))
            else:result=dict(hex=data.hex())
        else:result=dict(written=debug.write(a.address,data))
        print(json.dumps(result,indent=2))


if __name__=='__main__':main()
