#include "port_common.h"
#include "fenestra_memory.h"
#define PAGE 4096u
#define LIMIT (UINT64_C(1)<<39)
#define ADDRESS UINT64_C(0x0000fffffffff000)
#define UXN (UINT64_C(1)<<54)
#define PXN (UINT64_C(1)<<53)

static uint64_t *leaf_table(FxPortAddressSpace *s,uintptr_t va) {
    uint64_t *table=s->tables[0];
    for(uint32_t shift=30u;shift>12u;shift-=9u) {
        uint64_t *entry=&table[(va>>shift)&511u];
        if(!*entry) {
            if(s->used>=s->capacity)return 0;
            *entry=(uintptr_t)s->tables[s->used++]|3u;
        }
        if((*entry&3u)!=3u)return 0;
        uintptr_t next=(uintptr_t)(*entry&ADDRESS),begin=(uintptr_t)s->tables;
        if(next<begin || next>=begin+(uintptr_t)s->used*PAGE || (next&(PAGE-1u)))return 0;
        table=(uint64_t *)next;
    }
    return table;
}
FxResult fx_port_space_init(FxPortAddressSpace *s,void *tables,uint32_t capacity,
                            void *context,int (*probe)(void *,uintptr_t,uint32_t)) {
    uintptr_t begin=(uintptr_t)tables;
    if(!s || !tables || (begin&(PAGE-1u)) || capacity<3u || capacity>FX_PORT_TABLES ||
       begin>=LIMIT || (uintptr_t)capacity*PAGE>LIMIT-begin || !probe)return FX_ARGUMENT;
    if((uintptr_t)s<begin+(uintptr_t)capacity*PAGE && begin<(uintptr_t)s+sizeof(*s))return FX_ARGUMENT;
    if(s->tables || s->used || s->capacity || s->sealed)return FX_BUSY;
    /* Probing is read-only; no page is cleared before the complete pool passes. */
    for(uint32_t i=0;i<capacity;++i)if(!probe(context,begin+(uintptr_t)i*PAGE,FX_PORT_MAP_READ|FX_PORT_MAP_WRITE))return FX_CAPABILITY;
    memset(tables,0,(size_t)capacity*PAGE);
    *s=(FxPortAddressSpace){tables,1u,capacity,0u,0u,context,probe};return FX_OK;
}
FxResult fx_port_space_map_resolved(FxPortAddressSpace *s,uintptr_t begin,uint32_t bytes,uint32_t flags,
                                    int (*resolve)(void *,uintptr_t,uint32_t,uint64_t *)) {
    if(!s || !s->tables || !bytes || (begin&(PAGE-1u)) || (bytes&(PAGE-1u)) ||
       begin>=LIMIT || bytes>LIMIT-begin || !(flags&FX_PORT_MAP_READ) || (flags&~15u) ||
       ((flags&FX_PORT_MAP_WRITE) && (flags&FX_PORT_MAP_EXECUTE)))return FX_ARGUMENT;
    if(s->sealed)return FX_STATE;
    uintptr_t pool=(uintptr_t)s->tables,pool_end=pool+(uintptr_t)s->capacity*PAGE;
    if((flags&(FX_PORT_MAP_USER|FX_PORT_MAP_EXECUTE)) && begin<pool_end && pool<begin+bytes)return FX_CAPABILITY;
    /* Single-pass validate+map avoids duplicate AT S1E1R probes per page (O5). */
    uint32_t used_before=s->used;
    /* MAIR0=0xff in the private gate: normal WB, inner-shareable, AF, non-global (ASID-scoped). */
    uint64_t attributes=UINT64_C(3)|(UINT64_C(3)<<8)|(UINT64_C(1)<<10)|(UINT64_C(1)<<11)|UXN|PXN;
    if(!(flags&FX_PORT_MAP_WRITE))attributes|=UINT64_C(2)<<6;
    if(flags&FX_PORT_MAP_USER)attributes|=UINT64_C(1)<<6;
    if(flags&FX_PORT_MAP_EXECUTE)attributes&=~((flags&FX_PORT_MAP_USER)?UXN:PXN);
    /* Hoist L3 table walk across contiguous pages within each 2 MiB L2 block. */
    uint64_t *l3=0;
    uintptr_t l3_block=UINTPTR_MAX;
    for(uintptr_t va=begin;va<begin+bytes;va+=PAGE) {
        uint64_t pa=va;
        if(resolve) {
            if(!resolve(s->context,va,flags,&pa) || (pa&(PAGE-1u)) || pa>=(UINT64_C(1)<<48)) {
                if(va!=begin || s->used!=used_before)s->sealed=2u;
                return FX_CAPABILITY;
            }
        } else if(!s->owned_identity(s->context,va,flags)) {
            if(va!=begin || s->used!=used_before)s->sealed=2u;
            return FX_CAPABILITY;
        }
        uintptr_t blk=va>>21u;
        if(!l3 || blk!=l3_block) {
            l3=leaf_table(s,va);
            l3_block=blk;
            if(!l3){s->sealed=2u;return FX_BUDGET;}
        }
        uint64_t *pte=&l3[(va>>12)&511u];
        /* Failure poisons the unpublished view; the caller must discard it.
         * Never silently override an existing permission or keep building. */
        if(*pte){s->sealed=2u;return FX_INTEGRITY;}
        *pte=pa|attributes;
    }
    return FX_OK;
}
FxResult fx_port_space_map(FxPortAddressSpace *s,uintptr_t begin,uint32_t bytes,uint32_t flags) {
    return fx_port_space_map_resolved(s,begin,bytes,flags,0);
}
FxResult fx_port_space_seal(FxPortAddressSpace *s,uintptr_t *root) {
    if(!s || !root || !s->tables)return FX_ARGUMENT;
    if(s->sealed)return FX_STATE;
    s->sealed=1u;*root=(uintptr_t)s->tables;return FX_OK;
}
