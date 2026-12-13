#include "fenestra_core_port.h"
#include "fenestra_memory.h"
#include "fenestra_version.h"
#include "fenestra_native_display.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_ui_dispatch.h"

_Static_assert(FX_CORE_PORT_ABI == FX_CORE_PORT_ABI_VER, "core-port ABI constant sync");

static int native_entry(uint64_t address,uintptr_t base,uint32_t bytes) {
    return !(address&3u) && address>=base+sizeof(FxCorePort)+4u && address<=base+bytes-4u;
}

static uint32_t crc32_chunk(uint32_t crc,const uint8_t *p,uint32_t bytes) {
    static const uint32_t tbl[16]={
        UINT32_C(0x00000000),UINT32_C(0x1db71064),UINT32_C(0x3b6e20c8),UINT32_C(0x26d930ac),
        UINT32_C(0x76dc4190),UINT32_C(0x6b6b51f4),UINT32_C(0x4db26158),UINT32_C(0x5005713c),
        UINT32_C(0xedb88320),UINT32_C(0xf00f9344),UINT32_C(0xd6d6a3e8),UINT32_C(0xcb61b38c),
        UINT32_C(0x9b64c2b0),UINT32_C(0x86d3d2d4),UINT32_C(0xa00ae278),UINT32_C(0xbdbdf21c)
    };
    for(uint32_t i=0u;i<bytes;++i) {
        crc^=p[i];
        crc=(crc>>4u)^tbl[crc&15u];
        crc=(crc>>4u)^tbl[crc&15u];
    }
    return crc;
}

uint32_t fx_core_port_crc32(const void *data,uint32_t bytes) {
    const uint8_t *p=(const uint8_t *)data;
    if(!p || bytes<sizeof(FxCorePort))return 0u;
    uint32_t crc=crc32_chunk(UINT32_C(0xffffffff),p,12u);
    return ~crc32_chunk(crc,p+16u,bytes-16u);
}

FxResult fx_core_port_validate(const void *data,uint32_t bytes,uintptr_t base,
                               const uint8_t application[32],const uint8_t core[32]) {
    if(!data || !application || !core || !base || (base&7u) ||
       bytes<sizeof(FxCorePort)+8u || bytes>FX_CARD_READ_MAX || base>UINTPTR_MAX-bytes)
        return FX_ARGUMENT;
    FxCorePort port;
    memcpy(&port,data,sizeof(port));
    if(port.magic!=FX_CORE_PORT_MAGIC || port.abi!=FX_CORE_PORT_ABI ||
       port.header_bytes!=sizeof(port) ||
       port.crc32!=fx_core_port_crc32(data,bytes) ||
       memcmp(port.application,application,32u) || memcmp(port.core,core,32u))
        return FX_INTEGRITY;
    if(!native_entry(port.install,base,bytes) || !native_entry(port.attach,base,bytes) ||
       !native_entry(port.dispatch,base,bytes))return FX_BOUNDS;
    #define PROFILE_SIZE(object,accessor,type,slot) [slot]=sizeof(type),
    static const uint16_t profile_sizes[FX_CORE_PORT_IMPORT_COUNT]={
        FX_CORE_PORT_PROFILES(PROFILE_SIZE)
    };
    #undef PROFILE_SIZE
    for(uint32_t i=0;i<FX_CORE_PORT_IMPORT_COUNT;++i) {
        uint64_t pointer=port.imports[i];
        uint32_t size=profile_sizes[i];
        if(!native_entry(pointer,base,bytes) ||
           (size && ((pointer&7u) || size>base+bytes-pointer)))return FX_BOUNDS;
    }
    return FX_OK;
}

#if defined(FX_UNIVERSAL_CORE)
#include "card_boot_native.h"
#include <stdatomic.h>

#ifndef FX_NATIVE_PORT_REF
extern const FxCorePort __fx_native_port;
#define FX_NATIVE_PORT_REF __fx_native_port
#endif

static void record_boot_status(uintptr_t control_alias,uint32_t stage,FxResult result) {
    atomic_store_explicit((_Atomic uint32_t *)(control_alias + 20u),stage,memory_order_release);
    atomic_store_explicit((_Atomic uint32_t *)(control_alias + 24u),(uint32_t)result,memory_order_release);
}

typedef struct {
    const FxCardPayloadBoot *boot;
    uintptr_t arena_base;
    uintptr_t control_alias;
    uint8_t digest[32];
} CoreLoad;

static FxResult publish(void *context,const void *data,uint32_t bytes) {
    const CoreLoad *load=context;
    uintptr_t base=(uintptr_t)&FX_NATIVE_PORT_REF;
    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_VALIDATE,FX_OK);
    FxResult result=fx_core_port_validate(data,bytes,base,load->boot->application,load->digest);
    if(result!=FX_OK){record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_VALIDATE,result);return result;}
    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_COPY,FX_OK);
    result=load->boot->copy((uint32_t)(base-load->arena_base),data,bytes);
    if(result!=FX_OK){record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_COPY,result);return result;}
    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_INSTALL,FX_OK);
    result=((FxResult (*)(void))(uintptr_t)FX_NATIVE_PORT_REF.install)();
    if(result!=FX_OK){record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_INSTALL,result);return result;}
    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_ATTACH,FX_OK);
    result=((FxResult (*)(void))(uintptr_t)FX_NATIVE_PORT_REF.attach)();
    if(result==FX_TIMEOUT || result==FX_INTERRUPTED) {
        record_boot_status(load->control_alias,FX_BOOT_STAGE_ATTACH_DEFERRED,result);
        return result;
    }
    if(result!=FX_OK){record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_ATTACH,result);return result;}
    record_boot_status(load->control_alias,FX_BOOT_STAGE_COMPLETE,FX_OK);
    return FX_OK;
}

void fx_universal_core_start(const FxCardPayloadBoot *boot) {
    uintptr_t control_alias=FX_BOOT_ALIAS_ADDRESS;
    uintptr_t control_ro=FX_BOOT_CONTROL_ADDRESS;
    uintptr_t arena_base=FX_CARD_PAYLOAD_ADDRESS;
    char boot_drive='A';
    /* Validate boot pointer, ABI, and v2 control/drive fields BEFORE touching control_alias (F-14). */
    if(!boot || boot->abi!=FX_CARD_PAYLOAD_ABI || boot->bytes<FX_CARD_BOOT_V1_BYTES) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
        return;
    }
    if(boot->bytes>=FX_CARD_BOOT_V2_MIN_BYTES) {
        if((boot->alias_address&3u) || (boot->control_address&3u) || (boot->arena_address&7u)) {
            record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
            return;
        }
        if(boot->alias_address)control_alias=(uintptr_t)boot->alias_address;
        if(boot->control_address)control_ro=(uintptr_t)boot->control_address;
        if(boot->arena_address)arena_base=(uintptr_t)boot->arena_address;
        if(boot->boot_drive) {
            if(boot->boot_drive<(uint32_t)'A' || boot->boot_drive>(uint32_t)'Z') {
                record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
                return;
            }
            boot_drive=(char)boot->boot_drive;
        }
    }
    record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_OK);
    /* Non-PIE Core links against fixed FX_CARD_PAYLOAD_ADDRESS; fail closed on mismatched arena (P0-03). */
    if(arena_base!=(uintptr_t)FX_CARD_PAYLOAD_ADDRESS) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_CAPABILITY);
        return;
    }
    uintptr_t port_base=(uintptr_t)&FX_NATIVE_PORT_REF;
    if(port_base<=arena_base || (port_base-arena_base)>UINT32_MAX) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_BOUNDS);
        return;
    }
    uint32_t offset=(uint32_t)(port_base-arena_base);
    if(!boot->copy || !boot->application || !boot->target || !boot->target[0] ||
       !boot->image_bytes || boot->image_bytes>offset || boot->capacity<=offset) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
        return;
    }
    #define PORT_SUBDIR ":\\FENESTRA\\PORTS\\"
    char path[64];
    path[0]=boot_drive;
    memcpy(path+1u,PORT_SUBDIR,sizeof(PORT_SUBDIR)-1u);
    uint32_t end=1u+(uint32_t)(sizeof(PORT_SUBDIR)-1u);
    #undef PORT_SUBDIR
    for(const char *p=boot->target;*p;++p) {
        if(end>sizeof(path)-sizeof(".BIN")-1u) {
            record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_BOUNDS);
            return;
        }
        path[end++]=*p;
    }
    memcpy(path+end,".BIN",sizeof(".BIN"));
    CoreLoad load={.boot=boot,.arena_base=arena_base,.control_alias=control_alias};
    fx_sha256((const void *)arena_base,boot->image_bytes,load.digest);
    record_boot_status(control_alias,FX_BOOT_STAGE_PORT_READ,FX_OK);
    FxResult result=fx_card_boot_read(boot->io,path,sizeof(FxCorePort)+8u,boot->capacity-offset,
                                      25u,5000u,publish,&load);
    if(result!=FX_OK && atomic_load_explicit(
           (const _Atomic uint32_t *)(control_ro + 20u),memory_order_acquire)
           ==FX_BOOT_STAGE_PORT_READ) {
        record_boot_status(control_alias,FX_BOOT_STAGE_PORT_READ,result);
    }
}
#endif
