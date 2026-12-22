#ifndef FX_Z63_C201_TABLE_FOOTPRINT_H
#define FX_Z63_C201_TABLE_FOOTPRINT_H
#include <stdint.h>
#define FX_Z63_FOOTPRINT_2M 96u
#define FX_Z63_FOOTPRINT_1G 16u
#define FX_Z63_FOOTPRINT_VA_LIMIT (UINT64_C(1)<<39)
/* Distinct 1 GiB (L2) and 2 MiB (L3) blocks touched by mapped VA ranges. */
typedef struct {
    uint32_t m2[FX_Z63_FOOTPRINT_2M],m2_count;
    uint32_t g1[FX_Z63_FOOTPRINT_1G],g1_count;
} FxZ63TableFootprint;
static inline int fx_z63_footprint_remember(uint32_t *a,uint32_t *n,uint32_t cap,uint32_t key) {
    for(uint32_t i=0u;i<*n;++i)if(a[i]==key)return 1;
    if(*n>=cap)return 0;
    a[(*n)++]=key;return 1;
}
/* One L2 table per distinct 1 GiB block and one L3 table per distinct 2 MiB
 * block in [begin,end). Returns 0 if the bounded set overflows or the range
 * falls outside the port's 39-bit lower VA space; caller uses the automatic
 * conservative layout instead. */
static inline int fx_z63_footprint_add(FxZ63TableFootprint *f,uintptr_t begin,uintptr_t end) {
    if(end<=begin)return 1;
    if((uint64_t)begin>=FX_Z63_FOOTPRINT_VA_LIMIT || (uint64_t)end>FX_Z63_FOOTPRINT_VA_LIMIT)return 0;
    const uintptr_t block=(uintptr_t)1u<<21;
    uintptr_t at=begin&~(block-1u),last=(end-1u)&~(block-1u);
    for(;;) {
        if(!fx_z63_footprint_remember(f->m2,&f->m2_count,FX_Z63_FOOTPRINT_2M,(uint32_t)(at>>21)) ||
           !fx_z63_footprint_remember(f->g1,&f->g1_count,FX_Z63_FOOTPRINT_1G,(uint32_t)(at>>30)))return 0;
        if(at==last)return 1;
        at+=block;
    }
}
/* Track only the 1 GiB blocks containing a possible session allocation. */
static inline int fx_z63_footprint_window(FxZ63TableFootprint *f,uintptr_t begin,uintptr_t end) {
    if(end<=begin)return 1;
    if((uint64_t)begin>=FX_Z63_FOOTPRINT_VA_LIMIT || (uint64_t)end>FX_Z63_FOOTPRINT_VA_LIMIT)return 0;
    const uintptr_t block=(uintptr_t)1u<<30;
    uintptr_t at=begin&~(block-1u),last=(end-1u)&~(block-1u);
    for(;;) {
        if(!fx_z63_footprint_remember(f->g1,&f->g1_count,FX_Z63_FOOTPRINT_1G,(uint32_t)(at>>30)))return 0;
        if(at==last)return 1;
        at+=block;
    }
}
#endif
