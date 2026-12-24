#include "fenestra_core_port.h"
#include "fenestra_memory.h"
#include "fenestra_version.h"
#include "fenestra_nor_sdk.h"
#include "fenestra_native_display.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_hooks.h"
#include "fenestra_native_mapping.h"
#include "fenestra_native_apps.h"
#include "fenestra_module_bus.h"
#include "fenestra_platform_native.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_ptp.h"
#include "fenestra_observation.h"
#include "fenestra_startup_service.h"
#include "fenestra_startup_files.h"
#include "fenestra_native_font.h"
#include "fenestra_text_regions.h"
#include "fenestra_shared_accounts.h"
#include "fenestra_capacity.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_ui.h"
#include "fenestra_native_visibility.h"
#include "fenestra_module_manager.h"
#include "fenestra.h"
#include "fenestra_allocation_observer.h"
#include "fenestra_binding_store.h"
#include "fenestra_demo.h"
#include "fenestra_exec.h"
#include "fenestra_file_card.h"
#include "fenestra_file_observer.h"
#include "fenestra_loader.h"
#include "fenestra_mmu_context.h"
#include "fenestra_module.h"
#include "fenestra_module_index.h"
#include "fenestra_module_load_buffer.h"
#include "fenestra_native_text.h"
#include "fenestra_native_title.h"
#include "fenestra_platform.h"
#include "fenestra_records.h"
#include "fenestra_resident.h"
#include "fenestra_services.h"
#include "fenestra_startup.h"
#include "fenestra_text.h"
#include "fenestra_worker_wait.h"
#include "fenestra_card_payload.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_reader.h"
#include "fenestra_native_scene.h"
#include "fenestra_api.h"
#include "fenestra_capture.h"
#include <stddef.h>

_Static_assert(FX_CORE_PORT_ABI == FX_CORE_PORT_ABI_VER, "core-port ABI constant sync");

/* Canonical semantic ABI descriptor (also read by host/build_card_fenestra.py
 * from Core's ELF using its actual symbol size to compute the exact same
 * Core<->Port ABI SHA-256, SL-33). Fingerprints struct sizes and key field
 * offsets across profiles and Port-allocated shared runtime state structs
 * passed into Core (structural layout check; does not hash internal padding
 * bytes or same-width field/callback swaps). */
const uint32_t fx_core_abi_descriptor[]={
    FX_CORE_PORT_ABI,
    (uint32_t)sizeof(FxCorePort),
    FX_CORE_PORT_IMPORT_COUNT,
    (uint32_t)sizeof(FxImageBounds),
    (uint32_t)sizeof(FxNativeDisplayProfile),
    (uint32_t)sizeof(FxNativeLinuxProfile),
    (uint32_t)sizeof(FxNativePtpProfile),
    (uint32_t)sizeof(FxNativeRtosProfile),
    (uint32_t)sizeof(FxNativeUiDispatchProfile),
    (uint32_t)sizeof(FxNorApi),
    (uint32_t)sizeof(FxHookRegistry),
    (uint32_t)offsetof(FxHookRegistry,nor_pointers),
    (uint32_t)offsetof(FxHookRegistry,nor_cpu),
    (uint32_t)offsetof(FxHookRegistry,scene_layers),
    (uint32_t)offsetof(FxHookRegistry,patch_ddr),
    (uint32_t)sizeof(FxNorRedirectRegistry),
    (uint32_t)offsetof(FxNorRedirectRegistry,shadow_head),
    (uint32_t)sizeof(FxNorCpuNativeState),
    (uint32_t)sizeof(FxNativeL3Pool),
    (uint32_t)sizeof(FxSceneLayerRegistry),
    (uint32_t)sizeof(FxNativeMappingRegistry),
    (uint32_t)sizeof(FxNativeApps),
    (uint32_t)sizeof(FxModuleBus),
    (uint32_t)sizeof(FxNativeUiDispatch),
    (uint32_t)sizeof(FxPlatformOwner),
    (uint32_t)sizeof(FxNvmVirtualStore),
    (uint32_t)sizeof(FxNvmVirtualIO),
    (uint32_t)sizeof(FxNorCpuNativeProfile),
    (uint32_t)sizeof(FxNorCopySubmitPort),
    (uint32_t)sizeof(FxNorRedirectPort),
    (uint32_t)sizeof(FxPtp),
    (uint32_t)sizeof(FxRtos),
    (uint32_t)sizeof(FxLinuxBridge),
    (uint32_t)sizeof(FxObservation),
    (uint32_t)sizeof(FxStartupService),
    (uint32_t)offsetof(FxStartupService,shutdown_epoch),
    (uint32_t)offsetof(FxStartupService,shutdown_done_epoch),
    (uint32_t)offsetof(FxStartupService,phase),
    (uint32_t)offsetof(FxStartupService,error),
    (uint32_t)sizeof(FxStartupFiles),
    (uint32_t)sizeof(FxNativeFont),
    (uint32_t)sizeof(FxTextRegions),
    (uint32_t)sizeof(FxTextRegion),
    (uint32_t)sizeof(FxSharedAccounts),
    (uint32_t)sizeof(FxCapacityRegistry),
    (uint32_t)sizeof(FxNativeCapacityDomains),
    (uint32_t)sizeof(FxNativeUiSpace),
    (uint32_t)sizeof(FxNativeModules),
    (uint32_t)sizeof(FxNvmReplaySpec),
    (uint32_t)sizeof(FxNativeDisplay),
    (uint32_t)offsetof(FxNativeDisplay,preserve_backdrop),
    (uint32_t)offsetof(FxNativeDisplay,image_cache),
    (uint32_t)offsetof(FxNorRedirectRegistry,span_table),
    (uint32_t)offsetof(FxNorRedirectRegistry,retired),
    (uint32_t)offsetof(FxNorRedirectRegistry,res_table),
    (uint32_t)offsetof(FxNorRedirectRegistry,override_count),
    (uint32_t)offsetof(FxNorRedirectRegistry,active_copiers),
    (uint32_t)offsetof(FxNorRedirectRegistry,used),
    (uint32_t)offsetof(FxNorRedirectRegistry,revision),
    (uint32_t)offsetof(FxSceneLayerRegistry,global_attach_count),
    (uint32_t)offsetof(FxSceneLayerRegistry,global_surface),
    (uint32_t)offsetof(FxSceneLayerRegistry,lock),
    (uint32_t)offsetof(FxHookRegistry,used),
    (uint32_t)offsetof(FxHookRegistry,peak),
    (uint32_t)offsetof(FxHookRegistry,pages),
    (uint32_t)offsetof(FxNativeL3Pool,counts),
    (uint32_t)offsetof(FxNativeL3Pool,lock),
    (uint32_t)sizeof(FxNativeMenu),
    (uint32_t)offsetof(FxNativeMenu,backdrop),
    (uint32_t)sizeof(FxNativeTextBank),
    (uint32_t)sizeof(FxNativeUi),
    (uint32_t)sizeof(FxNativePage),
    (uint32_t)sizeof(FxNativeBackdrop),
    (uint32_t)sizeof(FxNativeRow),
    (uint32_t)sizeof(FxNativeEvent),
    (uint32_t)sizeof(FxNativeDescriptor),
    (uint32_t)sizeof(FxStartupFileProfile),
    (uint32_t)sizeof(FxNorCpuPort),
    (uint32_t)sizeof(FxObservationIO),
    (uint32_t)sizeof(FxObservationSegment),
    (uint32_t)sizeof(FxNativeFontProfile),
    (uint32_t)sizeof(FxPtpIdentity),
    (uint32_t)sizeof(FxNativeLayoutProfile),
    (uint32_t)sizeof(FxNativeMenuProfile),
    (uint32_t)sizeof(FxModuleManager),
    (uint32_t)sizeof(FxAccountRow),
    (uint32_t)sizeof(FxAllocationObserver),
    (uint32_t)sizeof(FxCapacityDomain),
    (uint32_t)sizeof(FxCardIO),
    (uint32_t)sizeof(FxCardReceipt),
    (uint32_t)sizeof(FxDemoScene),
    (uint32_t)sizeof(FxDiscoveredModule),
    (uint32_t)sizeof(FxExecArena),
    (uint32_t)sizeof(FxExecLayout),
    (uint32_t)sizeof(FxExecStorage),
    (uint32_t)sizeof(FxFileCard),
    (uint32_t)sizeof(FxFileObserver),
    (uint32_t)sizeof(FxIndexMemory),
    (uint32_t)sizeof(FxLease),
    (uint32_t)sizeof(FxLoader),
    (uint32_t)sizeof(FxModule),
    (uint32_t)sizeof(FxModuleDirectory),
    (uint32_t)sizeof(FxModuleInventory),
    (uint32_t)sizeof(FxModuleLoadBuffer),
    (uint32_t)sizeof(FxModuleStacks),
    (uint32_t)sizeof(FxNamedBinding),
    (uint32_t)sizeof(FxNativeAppEntry),
    (uint32_t)sizeof(FxNativeEntry),
    (uint32_t)sizeof(FxNativeMenuDrawProfile),
    (uint32_t)sizeof(FxNativeMmuContext),
    (uint32_t)sizeof(FxNativePtpDescriptor),
    (uint32_t)sizeof(FxNativeTextProfile),
    (uint32_t)sizeof(FxNativeTitleProfile),
    (uint32_t)sizeof(FxNativeView),
    (uint32_t)sizeof(FxNativeVisibilityProfile),
    (uint32_t)sizeof(FxPlatform),
    (uint32_t)sizeof(FxRecordProgram),
    (uint32_t)sizeof(FxResidentHost),
    (uint32_t)sizeof(FxRetainedAccount),
    (uint32_t)sizeof(FxRuntime),
    (uint32_t)sizeof(FxServiceBackend),
    (uint32_t)sizeof(FxServiceOwner),
    (uint32_t)sizeof(FxServiceReply),
    (uint32_t)sizeof(FxServiceRequest),
    (uint32_t)sizeof(FxStartup),
    (uint32_t)sizeof(FxStartupIO),
    (uint32_t)sizeof(FxTextFiles),
    (uint32_t)sizeof(FxWorkerWait),
    (uint32_t)offsetof(FxStartupFiles,clean_shutdown_epoch),
    (uint32_t)sizeof(FxCardPayloadBoot),
    (uint32_t)sizeof(FxNorCopyPort),
    (uint32_t)sizeof(FxNativeUiEditorProfile),
    (uint32_t)sizeof(FxNativeUiReaderProfile),
    (uint32_t)sizeof(FxNativeDialogStyle),
    (uint32_t)sizeof(FxModuleDirectoryEntry),
    (uint32_t)sizeof(FxCapacityClaim),
    (uint32_t)sizeof(FxAccountState),
    (uint32_t)sizeof(FxProviderContext),
    (uint32_t)sizeof(FxSceneStore),
    (uint32_t)sizeof(FxNativeSceneBudget),
    (uint32_t)sizeof(FxNativeSceneState),
    (uint32_t)sizeof(FxServiceExchange),
    (uint32_t)sizeof(FxModuleServices),
    (uint32_t)sizeof(FxTextRegionBranch),
    (uint32_t)sizeof(FxCaptureProfile)
};

void fx_core_port_abi_digest(uint8_t out[32]) {
    static const char tag[]="FXPORT-ABI-v2:";
    uint8_t buf[sizeof(tag)-1u + sizeof(fx_core_abi_descriptor)];
    memcpy(buf,tag,sizeof(tag)-1u);
    uint32_t count=(uint32_t)(sizeof(fx_core_abi_descriptor)/sizeof(fx_core_abi_descriptor[0]));
    for(uint32_t i=0u;i<count;++i) {
        uint32_t v=fx_core_abi_descriptor[i];
        uint32_t off=(uint32_t)(sizeof(tag)-1u)+i*4u;
        buf[off+0u]=(uint8_t)(v&0xffu);
        buf[off+1u]=(uint8_t)((v>>8u)&0xffu);
        buf[off+2u]=(uint8_t)((v>>16u)&0xffu);
        buf[off+3u]=(uint8_t)((v>>24u)&0xffu);
    }
    fx_sha256(buf,(uint32_t)sizeof(buf),out);
}

static int pie_rx_offset(uint64_t off,uint32_t rx_bytes) {
    return !(off&3u) && off>=sizeof(FxCorePort) && off<=rx_bytes-4u;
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

FxResult fx_core_port_validate(const void *data,uint32_t file_bytes,
                               const uint8_t application[32],const uint8_t core_abi[32]) {
    if(!data || !application || !core_abi ||
       file_bytes<sizeof(FxCorePort)+8u || file_bytes>FX_CARD_READ_MAX)
        return FX_ARGUMENT;
    FxCorePort port;
    memcpy(&port,data,sizeof(port));
    if(port.magic!=FX_CORE_PORT_MAGIC || port.abi!=FX_CORE_PORT_ABI ||
       port.header_bytes!=sizeof(port) ||
       port.crc32!=fx_core_port_crc32(data,file_bytes) ||
       memcmp(port.application,application,32u) || memcmp(port.core_abi,core_abi,32u))
        return FX_INTEGRITY;
    if(port.rx_bytes<4096u || (port.rx_bytes&4095u) || port.rx_bytes>FX_CARD_PIE_MAX_BYTES ||
       (port.rw_file_bytes&3u) || port.rw_file_bytes>port.rw_mem_bytes ||
       port.rw_mem_bytes>FX_CARD_PIE_MAX_BYTES-port.rx_bytes)
        return FX_BOUNDS;
    uint32_t total_mem=(port.rx_bytes+port.rw_mem_bytes+4095u)&~4095u;
    if(!total_mem || total_mem>FX_CARD_PIE_MAX_BYTES)return FX_BOUNDS;
    uint32_t file_data=port.rx_bytes+port.rw_file_bytes;
    if(port.reloc_offset!=file_data || port.reloc_offset>file_bytes)return FX_BOUNDS;
    uint32_t rem=file_bytes-port.reloc_offset;
    if((rem&3u) || port.reloc_count!=rem/4u)return FX_BOUNDS;
    if(port.core_import_count>65536u)return FX_BOUNDS;
    uint32_t iat_bytes=port.core_import_count*8u;
    if(iat_bytes) {
        if((port.core_import_hashes_offset&7u) || port.core_import_hashes_offset<sizeof(FxCorePort) ||
           port.core_import_hashes_offset>port.rx_bytes ||
           iat_bytes>port.rx_bytes-port.core_import_hashes_offset)
            return FX_BOUNDS;
        if((port.core_iat_offset&7u) || port.core_iat_offset<port.rx_bytes ||
           port.core_iat_offset>port.rx_bytes+port.rw_mem_bytes ||
           iat_bytes>(port.rx_bytes+port.rw_mem_bytes)-port.core_iat_offset)
            return FX_BOUNDS;
    }
    const uint8_t *rel=(const uint8_t *)data+port.reloc_offset;
    const uint32_t ptr_begin=(uint32_t)offsetof(FxCorePort,install);
    const uint32_t ptr_slots=3u+FX_CORE_PORT_IMPORT_COUNT;
    _Static_assert(3u+FX_CORE_PORT_IMPORT_COUNT<32u,"hdr_reloc_mask width");
    uint32_t hdr_reloc_mask=0u,prev=0u;
    for(uint32_t i=0u;i<port.reloc_count;++i) {
        uint32_t off;
        memcpy(&off,rel+(size_t)i*4u,4u);
        if((off&7u) || off<ptr_begin || off>file_data-8u || (i && off<=prev))return FX_INTEGRITY;
        prev=off;
        if(off<sizeof(FxCorePort)) {
            uint32_t slot=(off-ptr_begin)/8u;
            if(slot<ptr_slots)hdr_reloc_mask|=(UINT32_C(1)<<slot);
        }
    }
    if(hdr_reloc_mask!=((UINT32_C(1)<<ptr_slots)-1u))return FX_INTEGRITY;
    if(!pie_rx_offset(port.install,port.rx_bytes) ||
       !pie_rx_offset(port.attach,port.rx_bytes) ||
       !pie_rx_offset(port.dispatch,port.rx_bytes))
        return FX_BOUNDS;
    #define PROFILE_SIZE(object,accessor,type,slot) [slot]=sizeof(type),
    static const uint16_t profile_sizes[FX_CORE_PORT_IMPORT_COUNT]={
        FX_CORE_PORT_PROFILES(PROFILE_SIZE)
    };
    #undef PROFILE_SIZE
    for(uint32_t i=0u;i<FX_CORE_PORT_IMPORT_COUNT;++i) {
        uint64_t off=port.imports[i];
        uint32_t size=profile_sizes[i];
        if(!pie_rx_offset(off,port.rx_bytes) ||
           (size && ((off&7u) || size>port.rx_bytes-off)))
            return FX_BOUNDS;
    }
    return FX_OK;
}

FxResult fx_core_port_resolve_iat(const FxCoreExport *exports,uint32_t export_count,
                                  const uint64_t *import_hashes,uint32_t import_count,
                                  const void **iat_out) {
    if(!import_count)return FX_OK;
    if(!exports || !export_count || !import_hashes || !iat_out)return FX_ARGUMENT;
    for(uint32_t i=1u;i<export_count;++i) {
        if(exports[i].hash<=exports[i-1u].hash)return FX_INTEGRITY;
    }
    for(uint32_t i=0u;i<import_count;++i) {
        uint64_t want=import_hashes[i];
        uint32_t lo=0u,hi=export_count;
        const void *found=0;
        while(lo<hi) {
            uint32_t mid=lo+(hi-lo)/2u;
            if(exports[mid].hash==want){found=exports[mid].addr;break;}
            if(exports[mid].hash<want)lo=mid+1u;
            else hi=mid;
        }
        if(!found)return FX_CAPABILITY;
        iat_out[i]=found;
    }
    return FX_OK;
}

#if defined(FX_UNIVERSAL_CORE)
#include "fenestra_boot_control.h"
#include <stdatomic.h>

/* Writable Core .data globals (unlocked by SL-04 PIE DDR). */
const FxCorePort *fx_active_port = 0;
static FxImageBounds fx_runtime_bounds = {0};
static char fx_active_boot_drive = 'A';

extern const FxCoreExport fx_core_exports[];
extern const uint32_t fx_core_export_count;

char fx_core_boot_drive(void) {
    return fx_active_boot_drive;
}

void fx_core_image_bounds(FxImageBounds *out) {
    if(out)*out=fx_runtime_bounds;
}

static void record_boot_status(uintptr_t control_alias,uint32_t stage,FxResult result) {
    atomic_store_explicit((_Atomic uint32_t *)(control_alias + 20u),stage,memory_order_release);
    atomic_store_explicit((_Atomic uint32_t *)(control_alias + 24u),(uint32_t)result,memory_order_release);
    atomic_fetch_add_explicit((_Atomic uint32_t *)(control_alias + 36u),1u,memory_order_release);
}

typedef struct {
    const FxCardPayloadBoot *boot;
    uintptr_t control_alias;
    uint8_t core_abi[32];
} CoreLoad;

static FxResult publish(void *context,const void *data,uint32_t bytes) {
    const CoreLoad *load=context;
    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_VALIDATE,FX_OK);
    FxResult result=fx_core_port_validate(data,bytes,load->boot->application,load->core_abi);
    if(result!=FX_OK){record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_VALIDATE,result);return result;}

    FxCorePort hdr;
    memcpy(&hdr,data,sizeof(hdr));
    uint32_t total_mem=(hdr.rx_bytes+hdr.rw_mem_bytes+4095u)&~4095u;
    uint32_t file_data=hdr.rx_bytes+hdr.rw_file_bytes;

    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_COPY,FX_OK);
    void *raw=load->boot->io->allocate(load->boot->io->context,total_mem+4095u);
    if(!raw){record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_COPY,FX_BUDGET);return FX_BUDGET;}
    uintptr_t port_base=((uintptr_t)raw+4095u)&~(uintptr_t)4095u;
    memcpy((void *)port_base,data,file_data);
    if(total_mem>file_data)memset((void *)(port_base+file_data),0,total_mem-file_data);

    result=fx_card_pie_relocate((uint8_t *)port_base,file_data,(uint64_t)port_base,
                                (const uint8_t *)data+hdr.reloc_offset,hdr.reloc_count);
    if(result==FX_OK && hdr.core_import_count) {
        result=fx_core_port_resolve_iat(
            fx_core_exports,fx_core_export_count,
            (const uint64_t *)(port_base+hdr.core_import_hashes_offset),
            hdr.core_import_count,
            (const void **)(port_base+hdr.core_iat_offset));
    }
    if(result!=FX_OK) {
        load->boot->io->release(load->boot->io->context,raw);
        record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_VALIDATE,result);
        return result;
    }

    result=load->boot->protect_rx(port_base,hdr.rx_bytes,total_mem-hdr.rx_bytes);
    if(result!=FX_OK) {
        record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_COPY,result);
        return result;
    }

    fx_runtime_bounds.port_rx_begin=port_base;
    fx_runtime_bounds.port_rx_end=port_base+hdr.rx_bytes;
    fx_runtime_bounds.port_rw_begin=port_base+hdr.rx_bytes;
    fx_runtime_bounds.port_rw_end=port_base+total_mem;
    atomic_store_explicit((_Atomic uintptr_t *)&fx_active_port,port_base,memory_order_release);

    const FxCorePort *live=(const FxCorePort *)port_base;
    if(live->install<port_base+sizeof(FxCorePort) || live->install>port_base+hdr.rx_bytes-4u ||
       live->attach<port_base+sizeof(FxCorePort) || live->attach>port_base+hdr.rx_bytes-4u) {
        fx_runtime_bounds.port_rx_begin=0u;
        fx_runtime_bounds.port_rx_end=0u;
        fx_runtime_bounds.port_rw_begin=0u;
        fx_runtime_bounds.port_rw_end=0u;
        atomic_store_explicit((_Atomic uintptr_t *)&fx_active_port,0u,memory_order_release);
        record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_VALIDATE,FX_INTEGRITY);
        return FX_INTEGRITY;
    }
    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_INSTALL,FX_OK);
    result=((FxResult (*)(const FxCardPayloadBoot *))(uintptr_t)live->install)(load->boot);
    if(result!=FX_OK) {
        fx_runtime_bounds.port_rx_begin=0u;
        fx_runtime_bounds.port_rx_end=0u;
        fx_runtime_bounds.port_rw_begin=0u;
        fx_runtime_bounds.port_rw_end=0u;
        atomic_store_explicit((_Atomic uintptr_t *)&fx_active_port,0u,memory_order_release);
        record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_INSTALL,result);
        return result;
    }
    record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_ATTACH,FX_OK);
    result=((FxResult (*)(void))(uintptr_t)live->attach)();
    if(result==FX_TIMEOUT || result==FX_INTERRUPTED) {
        record_boot_status(load->control_alias,FX_BOOT_STAGE_ATTACH_DEFERRED,result);
        return result;
    }
    if(result!=FX_OK){record_boot_status(load->control_alias,FX_BOOT_STAGE_PORT_ATTACH,result);return result;}
    record_boot_status(load->control_alias,FX_BOOT_STAGE_COMPLETE,FX_OK);
    return FX_OK;
}

void fx_universal_core_start(const FxCardPayloadBoot *boot) {
    if(!boot)return;
    uintptr_t control_alias=FX_BOOT_ALIAS_ADDRESS;
    uintptr_t control_ro=FX_BOOT_CONTROL_ADDRESS;
    char boot_drive='A';
    /* Adopt valid boot->alias_address BEFORE recording early errors so targets
     * with a relocated alias VA (SL-26) never write to hardcoded 0x70000000. */
    if(boot->bytes>=FX_CARD_BOOT_V2_MIN_BYTES && boot->alias_address && !(boot->alias_address&3u))
        control_alias=(uintptr_t)boot->alias_address;
    if(boot->bytes>=FX_CARD_BOOT_V2_MIN_BYTES && boot->control_address && !(boot->control_address&3u))
        control_ro=(uintptr_t)boot->control_address;
    if(boot->abi!=FX_CARD_PAYLOAD_ABI || boot->bytes<FX_CARD_BOOT_V3_MIN_BYTES) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
        return;
    }
    if((boot->alias_address&3u) || (boot->control_address&3u) || (boot->arena_address&7u)) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
        return;
    }
    if(boot->boot_drive) {
        if(boot->boot_drive<(uint32_t)'A' || boot->boot_drive>(uint32_t)'Z') {
            record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
            return;
        }
        boot_drive=(char)boot->boot_drive;
    }
    record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_OK);
    if(!(boot->loader_flags & FX_CARD_BOOT_FLAG_PIE_DDR) || !boot->protect_rx ||
       !boot->image_base || (boot->image_base&4095u) ||
       boot->image_rx_bytes<4096u || (boot->image_rx_bytes&4095u) ||
       boot->image_mem_bytes<boot->image_rx_bytes || (boot->image_mem_bytes&4095u)) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_CAPABILITY);
        return;
    }
    if(!boot->io || !boot->copy || !boot->application || !boot->target || !boot->target[0]) {
        record_boot_status(control_alias,FX_BOOT_STAGE_CORE_ENTERED,FX_ARGUMENT);
        return;
    }
    fx_active_boot_drive=boot_drive;
    fx_runtime_bounds.core_rx_begin=(uintptr_t)boot->image_base;
    fx_runtime_bounds.core_rx_end=(uintptr_t)boot->image_base+boot->image_rx_bytes;
    fx_runtime_bounds.core_rw_begin=(uintptr_t)boot->image_base+boot->image_rx_bytes;
    fx_runtime_bounds.core_rw_end=(uintptr_t)boot->image_base+boot->image_mem_bytes;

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
    CoreLoad load={.boot=boot,.control_alias=control_alias};
    fx_core_port_abi_digest(load.core_abi);
    record_boot_status(control_alias,FX_BOOT_STAGE_PORT_READ,FX_OK);
    FxResult result=fx_card_boot_read(boot->io,path,sizeof(FxCorePort)+8u,FX_CARD_READ_MAX,
                                      25u,5000u,publish,&load);
    if(result!=FX_OK && atomic_load_explicit(
           (const _Atomic uint32_t *)(control_ro + 20u),memory_order_acquire)
           ==FX_BOOT_STAGE_PORT_READ) {
        record_boot_status(control_alias,FX_BOOT_STAGE_PORT_READ,result);
    }
}
#endif
