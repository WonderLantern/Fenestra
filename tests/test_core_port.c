#include "fenestra_core_port.h"
#include <assert.h>
#include <string.h>

enum { PORT_BYTES=4096 };
static const uintptr_t base=UINT32_C(0x401cc000);

static void make_port_image(uint8_t buf[PORT_BYTES],FxCorePort *out_hdr) {
    memset(buf,0x3cu,PORT_BYTES);
    FxCorePort port={
        .magic=FX_CORE_PORT_MAGIC,.abi=FX_CORE_PORT_ABI,.header_bytes=sizeof(port),
        .crc32=0u,.install=base+256u,.attach=base+264u,.dispatch=base+272u
    };
    memset(port.application,0xa5,sizeof(port.application));
    memset(port.core,0x5a,sizeof(port.core));
    for(uint32_t i=0;i<FX_CORE_PORT_IMPORT_COUNT;++i)port.imports[i]=base+512u+8u*i;
    memcpy(buf,&port,sizeof(port));
    port.crc32=fx_core_port_crc32(buf,PORT_BYTES);
    memcpy(buf,&port,sizeof(port));
    if(out_hdr)*out_hdr=port;
}

static void restamp(uint8_t buf[PORT_BYTES],const FxCorePort *hdr) {
    FxCorePort copy=*hdr;
    copy.crc32=0u;
    memcpy(buf,&copy,sizeof(copy));
    copy.crc32=fx_core_port_crc32(buf,PORT_BYTES);
    memcpy(buf,&copy,sizeof(copy));
}

int main(void) {
    uint8_t buf[PORT_BYTES];
    FxCorePort original;
    make_port_image(buf,&original);
    const FxCorePort *view=(const FxCorePort *)(const void *)buf;
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_OK);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.core,original.core)==FX_INTEGRITY);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.application)==FX_INTEGRITY);
    assert(fx_core_port_validate(view,sizeof(original),base,original.application,original.core)==FX_ARGUMENT);
    assert(fx_core_port_validate(view,PORT_BYTES,UINTPTR_MAX-7u,original.application,original.core)==FX_ARGUMENT);

    /* Body bit-flip outside header MUST be rejected by whole-image CRC-32 (P0-01). */
    buf[300]^=0x01u;
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_INTEGRITY);
    buf[300]^=0x01u;
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_OK);

    /* Corrupted CRC-32 field itself MUST be rejected. */
    FxCorePort port=original;
    port.crc32^=1u;
    memcpy(buf,&port,sizeof(port));
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_INTEGRITY);

    /* Restamped header with invalid ABI or bounds MUST still fail closed on the exact check. */
    port=original;++port.abi;restamp(buf,&port);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_INTEGRITY);
    port=original;port.install=base;restamp(buf,&port);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_BOUNDS);
    port=original;port.dispatch=base+PORT_BYTES;restamp(buf,&port);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_BOUNDS);
    port=original;port.imports[0]=0u;restamp(buf,&port);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_BOUNDS);
    port=original;port.imports[3]+=4u;restamp(buf,&port);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_BOUNDS);
    port=original;port.imports[3]=base+PORT_BYTES-8u;restamp(buf,&port);
    assert(fx_core_port_validate(view,PORT_BYTES,base,original.application,original.core)==FX_BOUNDS);
    return 0;
}
