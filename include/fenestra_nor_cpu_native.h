#ifndef FENESTRA_NOR_CPU_NATIVE_H
#define FENESTRA_NOR_CPU_NATIVE_H
#include "fenestra_nor_cpu.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#include <stdatomic.h>
#include <stddef.h>

typedef struct { uint64_t begin,end; } FxNorCpuRange;
typedef struct {
    FxNativeMmuContext *mmu;
    int32_t (*translate)(void *,uint64_t,uint64_t *,int32_t);
    int32_t (*attributes)(void *,uint64_t,uint32_t *,int32_t);
    int32_t (*map)(void *,uint64_t,uint64_t,uint64_t,uint32_t,uint32_t,int32_t);
    int32_t (*unmap)(void *,uint64_t,uint64_t,uint32_t,int32_t);
    void (*invalidate)(void);
    void (*spin_init)(void *);
    int32_t (*spin_try)(void *),(*spin_unlock)(void *);
    const volatile int32_t *mutex,*event;
    void (*volatile *callback)(void);
    int32_t (*mutex_lock)(int32_t),(*mutex_try_lock)(int32_t),(*mutex_unlock)(int32_t);
    int32_t (*post)(int32_t,uint32_t),(*clear)(int32_t,uint32_t);
    int32_t (*wait)(int32_t,uint32_t,uint32_t,uint32_t *);
    uint64_t ram_begin,ram_end,code_begin,code_end;
    const FxNorCpuRange *protected_ranges;
    uint32_t protected_count,reserved;
} FxNorCpuNativeProfile;
_Static_assert(sizeof(FxNorCpuRange)==16u,"NOR CPU protected range layout");
_Static_assert(offsetof(FxNorCpuNativeProfile,ram_begin)==144u &&
               offsetof(FxNorCpuNativeProfile,protected_ranges)==176u &&
               offsetof(FxNorCpuNativeProfile,protected_count)==184u &&
               sizeof(FxNorCpuNativeProfile)==192u,"NOR CPU native profile layout");
typedef struct {
    _Atomic uint32_t writers,enabled,request;
    _Alignas(8) uint8_t lock[16];
    FxResult (*body)(void *);void *argument;
    const FxNorCpuNativeProfile *profile;
    _Atomic uint32_t ran;
    FxResult result;
    FxNativeL3Pool l3_pool;
} FxNorCpuNativeState;
FxNativeL3Pool *fx_native_mmu_l3_pool(void);
uint64_t fx_native_mmu_lock_enter(int32_t (*spin_try)(void *),FxNativeMmuContext *source,FxNativeMmuContext *view);
int64_t fx_native_mmu_lock_leave(uint64_t token,int32_t (*spin_unlock)(void *),FxNativeMmuContext *source,const FxNativeMmuContext *view);
uint64_t fx_native_nor_mmu_enter(const FxNorCpuNativeProfile *,FxNativeMmuContext *);
int64_t fx_native_nor_mmu_leave(uint64_t,const FxNorCpuNativeProfile *,FxNativeMmuContext *);
FxResult fx_native_nor_callback_request(void (*)(void),const FxNorCpuNativeProfile *);
int32_t fx_native_nor_callback_wrapper(void (*)(void),const FxNorCpuNativeProfile *);
FxNorCpuPort fx_native_nor_cpu_port(const FxNorCpuNativeProfile *);
FxNorCpuPort fx_native_nor_cpu_make_port(const void *);
#endif
