"""Materialize local-only assembly includes from an already pinned original image."""
from pathlib import Path
from profile_registry import displaced_sites

SITES = displaced_sites()
def prepare(target,original,out):
    generated=[]
    for label,address in SITES[target].items():
        data=original[address-0x40160000:address-0x40160000+16]
        if len(data)!=16:raise ValueError('displaced window out of bounds')
        path=Path(out)/(label+'.inc')
        path.write_text('.byte '+','.join(str(b) for b in data)+'\n',encoding='ascii')
        generated.append(path)
    return generated
