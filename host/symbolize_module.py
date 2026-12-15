"""Resolve a retained module PC using its matching unstripped local ELF."""
import argparse
from pathlib import Path
import shutil
import subprocess

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--elf',type=Path,required=True)
    parser.add_argument('--base',type=lambda s:int(s,0),required=True)
    parser.add_argument('--pc',type=lambda s:int(s,0),action='append',required=True)
    parser.add_argument('--timeout',type=int,default=30,help='addr2line timeout in seconds (default: 30)')
    args=parser.parse_args(argv)
    if args.timeout<1:parser.error('--timeout must be a positive integer')
    tool=shutil.which('llvm-addr2line') or shutil.which('addr2line')
    if not tool:parser.error('LLVM addr2line is required')
    if args.base<0 or any(pc<args.base or pc>0xffffffffffffffff for pc in args.pc):parser.error('PC must be at or above the mapped module base')
    subprocess.run([tool,'-e',str(args.elf.resolve(strict=True)),'-f','-C',
        *[hex(pc-args.base) for pc in args.pc]],check=True,timeout=args.timeout)

if __name__=='__main__':main()
