#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#include <stdatomic.h>

#define NATIVE(address,type) ((type)(uintptr_t)(address))

#ifndef FX_BOOT_MAX_DRIVE_INDEX
#define FX_BOOT_MAX_DRIVE_INDEX 1u
#endif
#ifndef FX_BOOT_MOUNT_PENDING_0
#define FX_BOOT_MOUNT_PENDING_0 UINT32_C(0x80001002)
#endif
#ifndef FX_BOOT_MOUNT_PENDING_1
#define FX_BOOT_MOUNT_PENDING_1 UINT32_C(0x80001003)
#endif

static FxCardMountState single_drive_state(char letter) {
    const char spec[3]={letter,':','\0'};
    uint32_t drive=NATIVE(FX_BOOT_DRIVE_INDEX,uint32_t (*)(const char *))(spec);
    if((drive&UINT32_C(0x80000000)) || drive>FX_BOOT_MAX_DRIVE_INDEX)return FX_CARD_MOUNT_PENDING;
    uint32_t status=NATIVE(FX_BOOT_DRIVE_STATUS,uint32_t (*)(uint32_t))(drive);
    if(status==0u)return FX_CARD_MOUNT_READY;
    if(status==FX_BOOT_MOUNT_PENDING_0 || status==FX_BOOT_MOUNT_PENDING_1)
        return FX_CARD_MOUNT_PENDING;
    return FX_CARD_MOUNT_FAILED;
}

/* Slot 0 exclusive boot: only query FX_BOOT_DRIVE; never probe or wait on secondary slots. */
FxCardMountState fx_card_boot_mount_state(void *context) {
    (void)context;
    return single_drive_state((char)FX_BOOT_DRIVE);
}

uint64_t fx_card_boot_clock_ms(void *unused) {
    (void)unused;
    uint64_t ticks,frequency;
    __asm__ volatile("isb; mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=&r"(ticks),"=r"(frequency));
    if(!frequency || frequency>UINT64_MAX/1000u)return 0u;
    return (ticks/frequency)*1000u+((ticks%frequency)*1000u)/frequency;
}

FxResult fx_card_boot_wait_ms(void *unused,uint32_t ticks) {
    (void)unused;
    return NATIVE(FX_BOOT_DELAY,int32_t (*)(uint32_t))(ticks)?FX_IO:FX_OK;
}

void *fx_card_boot_allocate(void *unused,uint32_t bytes) {
    (void)unused;
    return NATIVE(FX_BOOT_ALLOCATE,void *(*)(uint32_t,uint32_t))(bytes,0u);
}

void fx_card_boot_release(void *unused,void *memory) {
    (void)unused;
    NATIVE(FX_BOOT_FREE,void (*)(void *))(memory);
}

int32_t fx_card_boot_open(void *context,const char *path,uint32_t mode) {
    (void)context;
    if(mode!=FX_TEXT_READ || !path)return -1;
    /* Reject any non-slot-0 boot path during loader/Core bootstrap. */
    if(path[0]!=(char)FX_BOOT_DRIVE || path[1]!=':')return -1;
    return NATIVE(FX_BOOT_OPEN,int32_t (*)(const char *,uint32_t,uint32_t))(path,0u,0u);
}

uint32_t fx_card_boot_read_native(void *unused,int32_t fd,void *buffer,uint32_t bytes,uint32_t *actual) {
    (void)unused;
    return NATIVE(FX_BOOT_READ,uint32_t (*)(int32_t,void *,uint32_t,uint32_t *))(fd,buffer,bytes,actual);
}

uint32_t fx_card_boot_close(void *unused,int32_t fd) {
    (void)unused;
    return NATIVE(FX_BOOT_CLOSE,uint32_t (*)(int32_t))(fd);
}

#define PHYS_MASK UINT64_C(0x0000fffffffff000)

#ifndef FX_BOOT_DDR_MIN
#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)
#endif
#ifndef FX_BOOT_DDR_MAX
#define FX_BOOT_DDR_MAX UINT64_C(0xa80000000)
#endif

static int is_ddr_pa(uint64_t pa) {
    return pa>=FX_BOOT_DDR_MIN && pa<FX_BOOT_DDR_MAX;
}

int fx_card_boot_control_ready(void) {
    uint64_t r=fx_translation_probe(FX_BOOT_CONTROL_ADDRESS,FX_TRANSLATE_EL1_READ);
    return !(r&1u) && is_ddr_pa(r&PHYS_MASK);
}

void fx_card_boot_invalidate_tlb(void) {
    NATIVE(FX_BOOT_INVALIDATE_ALL,void (*)(void))();
}

static int overlaps_page(uintptr_t address,uint32_t bytes,uintptr_t target) {
    uintptr_t page=target&~(uintptr_t)(FX_BOOT_PAGE-1u);
    return page>=address && page<address+bytes;
}

/* Migrate a contiguous non-DDR range [address, address+bytes) to DDR backing.
 * Caller guarantees all pages in [address, address+bytes) are non-DDR. */
static FxResult migrate_span(uintptr_t address,uint32_t bytes,uint32_t executable,
                             const void *src_data,uint32_t src_bytes,int copy_existing) {
    if(copy_existing && (overlaps_page(address,bytes,FX_BOOT_UNMAP) ||
                         overlaps_page(address,bytes,FX_BOOT_MAP) ||
                         overlaps_page(address,bytes,FX_BOOT_INVALIDATE_ALL)))
        return FX_CAPABILITY;
    uint32_t orig_attr=0u;
    if(NATIVE(FX_BOOT_ATTRIBUTES,int32_t (*)(uintptr_t,uint32_t *))(address,&orig_attr))
        return FX_CAPABILITY;
    void *raw=fx_card_boot_allocate(0,bytes+FX_BOOT_PAGE-1u);
    if(!raw)return FX_BUDGET;
    uintptr_t ddr=((uintptr_t)raw+(FX_BOOT_PAGE-1u))&~(uintptr_t)(FX_BOOT_PAGE-1u);
    for(uint32_t off=0u;off<bytes;off+=FX_BOOT_PAGE) {
        uint64_t w=fx_translation_probe(ddr+off,FX_TRANSLATE_EL1_WRITE);
        if((w&1u) || !is_ddr_pa(w&PHYS_MASK)){fx_card_boot_release(0,raw);return FX_CAPABILITY;}
    }
    /* Query normal kernel DDR attributes from `ddr` (NOT SPI NOR XIP `address`)
     * to prevent mismatched cacheability/shareability aliasing (P1-02). */
    uint32_t ddr_attr=0u;
    if(NATIVE(FX_BOOT_ATTRIBUTES,int32_t (*)(uintptr_t,uint32_t *))(ddr,&ddr_attr)) {
        fx_card_boot_release(0,raw);return FX_CAPABILITY;
    }
    if(src_data) {
        memcpy((void *)ddr,src_data,src_bytes);
        if(src_bytes<bytes)memset((void *)(ddr+src_bytes),0,bytes-src_bytes);
    } else if(copy_existing) {
        memcpy((void *)ddr,(const void *)address,bytes);
    } else {
        memset((void *)ddr,0,bytes);
    }
    fx_card_boot_clean(ddr,bytes);
    if(NATIVE(FX_BOOT_UNMAP,int32_t (*)(uintptr_t,uint64_t))(address,bytes)) {
        fx_card_boot_release(0,raw);return FX_IO;
    }
    fx_card_boot_invalidate_tlb();
    uint32_t perm=(ddr_attr&~3u)|(executable?3u:1u);
    /* Coalesce physically contiguous DDR runs to minimize FX_BOOT_MAP calls. */
    for(uint32_t off=0u;off<bytes;) {
        uint64_t run_pa=fx_translation_probe(ddr+off,FX_TRANSLATE_EL1_READ)&PHYS_MASK;
        uint32_t run_len=FX_BOOT_PAGE;
        while(off+run_len<bytes) {
            uint64_t next_pa=fx_translation_probe(ddr+off+run_len,FX_TRANSLATE_EL1_READ)&PHYS_MASK;
            if(next_pa!=run_pa+run_len)break;
            run_len+=FX_BOOT_PAGE;
        }
        if(NATIVE(FX_BOOT_MAP,int32_t (*)(uintptr_t,uint64_t,uint64_t,uint32_t))
            (address+off,run_len,run_pa,perm)) {
            /* Restore unmapped tail back to identity XIP PA so no unmapped Data Abort hole remains. */
            (void)NATIVE(FX_BOOT_MAP,int32_t (*)(uintptr_t,uint64_t,uint64_t,uint32_t))
                (address+off,bytes-off,(uint64_t)(address+off),orig_attr);
            fx_card_boot_invalidate_tlb();
            if(off==0u)fx_card_boot_release(0,raw);
            return FX_IO;
        }
        off+=run_len;
    }
    fx_card_boot_invalidate_tlb();
    if(executable)fx_card_boot_sync_instructions();
    return FX_OK;
}

static FxResult ensure_ddr_common(uintptr_t address,uint32_t bytes,uint32_t executable,
                                  const void *src_data,uint32_t src_bytes,int copy_existing) {
    if(!bytes || ((address|bytes)&(FX_BOOT_PAGE-1u)) || (src_data && src_bytes>bytes))return FX_ARGUMENT;
    if(*(const volatile uint8_t *)(uintptr_t)(FX_BOOT_MMU_CONTEXT+0x38u))return FX_CAPABILITY;
    uint32_t ddr_pages=0u,total_pages=bytes/FX_BOOT_PAGE;
    for(uint32_t off=0u;off<bytes;off+=FX_BOOT_PAGE) {
        uint64_t r=fx_translation_probe(address+off,FX_TRANSLATE_EL1_READ);
        if(!(r&1u) && is_ddr_pa(r&PHYS_MASK))++ddr_pages;
    }
    if(ddr_pages==total_pages)return src_data?FX_BUSY:FX_OK;
    if(ddr_pages==0u)return migrate_span(address,bytes,executable,src_data,src_bytes,copy_existing);
    /* Mixed span: migrate ONLY non-DDR pages so already-DDR pages are never wiped. */
    if(src_data) {
        /* Migrate missing pages first, then return FX_BUSY so caller writes via alias cleanly. */
        for(uint32_t off=0u;off<bytes;off+=FX_BOOT_PAGE) {
            uint64_t r=fx_translation_probe(address+off,FX_TRANSLATE_EL1_READ);
            if(!(r&1u) && is_ddr_pa(r&PHYS_MASK))continue;
            FxResult mr=migrate_span(address+off,FX_BOOT_PAGE,executable,0,0u,0);
            if(mr!=FX_OK)return mr;
        }
        return FX_BUSY;
    }
    for(uint32_t off=0u;off<bytes;off+=FX_BOOT_PAGE) {
        uint64_t r=fx_translation_probe(address+off,FX_TRANSLATE_EL1_READ);
        if(!(r&1u) && is_ddr_pa(r&PHYS_MASK))continue;
        FxResult mr=migrate_span(address+off,FX_BOOT_PAGE,executable,0,0u,copy_existing);
        if(mr!=FX_OK)return mr;
    }
    return FX_OK;
}

FxResult fx_card_boot_ensure_ddr(uintptr_t address,uint32_t bytes,uint32_t executable) {
    return ensure_ddr_common(address,bytes,executable,0,0u,0);
}

FxResult fx_card_boot_ensure_ddr_data(uintptr_t address,uint32_t bytes,uint32_t executable,
                                      const void *data,uint32_t data_bytes) {
    if(!data || !data_bytes)return FX_ARGUMENT;
    return ensure_ddr_common(address,bytes,executable,data,data_bytes,0);
}

FxResult fx_card_boot_ensure_ddr_copy(uintptr_t address,uint32_t bytes,uint32_t executable) {
    return ensure_ddr_common(address,bytes,executable,0,0u,1);
}

FxResult fx_card_boot_map_alias_raw(uintptr_t address,uintptr_t alias) {
    if((address|alias)&(FX_BOOT_PAGE-1u))return FX_ARGUMENT;
    if(*(const volatile uint8_t *)(uintptr_t)(FX_BOOT_MMU_CONTEXT+0x38u))
        return FX_CAPABILITY;
    uint64_t read=fx_translation_probe(address,FX_TRANSLATE_EL1_READ);
    uint64_t physical=read&PHYS_MASK;
    if((read&1u) || !is_ddr_pa(physical) ||
       !(fx_translation_probe(address,FX_TRANSLATE_EL1_WRITE)&1u))return FX_CAPABILITY;
    if(!(fx_translation_probe(alias,FX_TRANSLATE_EL1_READ)&1u))return FX_BUSY;
    uint32_t attributes=0u;
    if(NATIVE(FX_BOOT_ATTRIBUTES,int32_t (*)(uintptr_t,uint32_t *))
        (address,&attributes))return FX_CAPABILITY;
    if(NATIVE(FX_BOOT_MAP,int32_t (*)(uintptr_t,uint64_t,uint64_t,uint32_t))
        (alias,FX_BOOT_PAGE,physical,attributes&~3u))return FX_IO;
    return FX_OK;
}

FxResult fx_card_boot_unmap_alias_raw(uintptr_t alias) {
    return NATIVE(FX_BOOT_UNMAP,int32_t (*)(uintptr_t,uint64_t))(alias,FX_BOOT_PAGE)?FX_CLOSE:FX_OK;
}

FxResult fx_card_boot_map_alias(uintptr_t address,uintptr_t alias) {
    FxResult r=fx_card_boot_map_alias_raw(address,alias);
    if(r!=FX_OK)return r;
    fx_card_boot_invalidate_tlb();
    uint64_t physical=fx_translation_probe(address,FX_TRANSLATE_EL1_READ)&PHYS_MASK;
    uint64_t writable=fx_translation_probe(alias,FX_TRANSLATE_EL1_WRITE);
    if(!(writable&1u) && (writable&PHYS_MASK)==physical)return FX_OK;
    return fx_card_boot_unmap_alias(alias)!=FX_OK?FX_CLOSE:FX_CAPABILITY;
}

FxResult fx_card_boot_ensure_alias(uintptr_t address,uintptr_t alias) {
    if((address|alias)&(FX_BOOT_PAGE-1u))return FX_ARGUMENT;
    /* Check existing writable DDR alias FIRST so post-boot private_roots activation
     * never blocks notify_shutdown() or state_publish() on an already-live alias (P1-02). */
    uint64_t src=fx_translation_probe(address,FX_TRANSLATE_EL1_READ);
    uint64_t dst=fx_translation_probe(alias,FX_TRANSLATE_EL1_WRITE);
    if(!(src&1u) && !(dst&1u) && is_ddr_pa(src&PHYS_MASK) && (src&PHYS_MASK)==(dst&PHYS_MASK))
        return FX_OK;
    FxResult r=fx_card_boot_map_alias(address,alias);
    if(r!=FX_BUSY)return r;
    src=fx_translation_probe(address,FX_TRANSLATE_EL1_READ);
    dst=fx_translation_probe(alias,FX_TRANSLATE_EL1_WRITE);
    if(!(src&1u) && !(dst&1u) && is_ddr_pa(src&PHYS_MASK) && (src&PHYS_MASK)==(dst&PHYS_MASK))
        return FX_OK;
    return FX_BUSY;
}

FxResult fx_card_boot_unmap_alias(uintptr_t alias) {
    FxResult r=fx_card_boot_unmap_alias_raw(alias);
    fx_card_boot_invalidate_tlb();
    return r;
}

void fx_card_boot_clean(uintptr_t alias,uint32_t bytes) {
    uint64_t ctr;
    __asm__ volatile("mrs %0,ctr_el0":"=r"(ctr));
    uintptr_t line=(uintptr_t)4u<<((ctr>>16u)&15u);
    uintptr_t end=alias+bytes;
    for(uintptr_t p=alias&~(line-1u);p<end;p+=line)
        __asm__ volatile("dc cvau,%0"::"r"(p):"memory");
}

void fx_card_boot_sync_instructions(void) {
    __asm__ volatile("dsb ish; ic ialluis; dsb ish; isb":::"memory");
}
