"""Original main UI loops only; never replace nested timer helper calls."""
import hashlib,struct,sys
from pathlib import Path
_HOST_DIR = str(Path(__file__).resolve().parents[1] / 'host')
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)
from profile_registry import ui_dispatch_profiles

BASE=0x40160000
PROFILES=ui_dispatch_profiles()
def call(address,target):
 delta=target-address
 if delta%4 or not -(1<<27)<=delta<(1<<27):raise ValueError('UI call out of range')
 return struct.pack('<I',0x94000000|((delta//4)&0x3ffffff))
def sites(target):
 return {address:'fx_native_ui_'+kind+'_native' for pair in PROFILES[target]['loops'] for address,kind in zip(pair,['wait','poll'])}
def verify_original(target,data):
 p=PROFILES[target]
 if hashlib.sha256(data).hexdigest()!=p['sha256']:raise ValueError('original UI profile identity differs')
 def block(a,n):return data[a-BASE:a-BASE+n]
 for wait,poll in p['loops']:
  if block(wait,4)!=call(wait,p['wait']) or block(poll,4)!=call(poll,p['poll']):raise ValueError('UI main loop call differs')
  if block(wait-8,4)!=call(wait-8,p['event_group']) or block(wait+16,4)!=call(wait+16,p['event_wait']):raise ValueError('UI event-group wait edge differs')
  if block(wait+4,4)!=bytes.fromhex('e203002a'):raise ValueError('native timeout not passed as w2')
  start=p.get('argument_setups',{}).get(poll,poll-4)
  if struct.unpack('<I',block(start,4))[0]&0xffc003ff!=0x910003e0:raise ValueError('native flags not an original stack array')
  # C532 inlines two memset sequences after ADD x0,SP. Permit only explicit
  # zero stores to SP with no writeback/call/register mutation in that gap.
  for at in range(start+4,poll,4):
   word=struct.unpack('<I',block(at,4))[0]
   if (word&0xffc003ff not in (0x390003ff,0x790003ff,0xb90003ff,0xf90003ff,0x3d8003e0) and
       word&0xffc07fff not in (0xa9007fff,0xad0003e0)):
    raise ValueError('original flags pointer clobbered before pump')
 if hashlib.sha256(block(p['current_task'],8)).hexdigest()!='42810809c1288bee7e5f0b8743a134e2486a4b93ea7041006c6c220d13d02298':raise ValueError('original TPIDR task ABI differs')
 a=p['wake_reference'];setter=p['event_set']
 wake_imm=p.get('wake_imm_word',bytes.fromhex('e1030b32'))
 if block(a,12)!=call(a,p['event_group'])+wake_imm+call(a+8,setter):
  raise ValueError('original UI coalescing wake producer differs')
 branch=struct.pack('<I',0x14000000|(((p['event_set_native']-(setter+8))//4)&0x3ffffff))
 if hashlib.sha256(block(setter,8)).hexdigest()!='22755fbc7b9ff15cbf25d362629d4fac4657bb7440248e22574b914627c4506d' or block(setter+8,4)!=branch or struct.unpack('<I',block(setter+12,4))[0]!=0xd65f03c0:
  raise ValueError('original event-group setter ABI differs')
 return dict(target=target,original_sha256=p['sha256'],main_loops=5,main_loop_calls=10,task_pointer_word=0,
  fixed_timer_slots_used=0,nested_timer_entry_replaced=False,wake_mask=p['wake_mask'],wake_reference=hex(a))
