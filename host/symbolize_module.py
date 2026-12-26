"""Resolve a retained module PC using its matching unstripped local ELF."""
import argparse
from pathlib import Path
import shutil
import subprocess


def _find_tool_or_clang_sibling(name: str) -> str | None:
    hit = shutil.which(name)
    if hit:
        return hit
    clang = shutil.which('clang')
    if clang:
        cp = Path(clang).resolve()
        sib = cp.with_name(name + cp.suffix)
        if sib.is_file():
            return str(sib)
    return None


def _build_symbolize_cmd(elf_path: str, addrs: list[str]) -> list[str] | None:
    llvm_a2l = _find_tool_or_clang_sibling('llvm-addr2line')
    if llvm_a2l:
        return [llvm_a2l, '-e', elf_path, '-f', '-C', *addrs]
    llvm_sym = _find_tool_or_clang_sibling('llvm-symbolizer')
    if llvm_sym:
        return [llvm_sym, '--output-style=GNU', '-f', '-C', '--no-inlines', f'--obj={elf_path}', *addrs]
    gnu_a2l = shutil.which('addr2line')
    if gnu_a2l:
        return [gnu_a2l, '-e', elf_path, '-f', '-C', *addrs]
    return None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--elf',type=Path,required=True)
    parser.add_argument('--base',type=lambda s:int(s,0),required=True)
    parser.add_argument('--pc',type=lambda s:int(s,0),action='append',required=True)
    parser.add_argument('--timeout',type=int,default=30,help='addr2line timeout in seconds (default: 30)')
    args=parser.parse_args(argv)
    if args.timeout<1:parser.error('--timeout must be a positive integer')
    if args.base<0 or any(pc<args.base or pc>0xffffffffffffffff for pc in args.pc):parser.error('PC must be at or above the mapped module base')
    cmd=_build_symbolize_cmd(str(args.elf.resolve(strict=True)),[hex(pc-args.base) for pc in args.pc])
    if not cmd:parser.error('llvm-addr2line, addr2line, or llvm-symbolizer is required')
    subprocess.run(cmd,check=True,timeout=args.timeout)

if __name__=='__main__':main()
