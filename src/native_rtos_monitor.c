#include "core_port_profiles.h"
/* Native EL1 debugger. Direct reads/writes use the requested native address.
 * Address classification and memory permission policy are not admission gates. */
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "fenestra_native_rtos.h"
#include "native_translation_impl.h"
#ifdef FX_UNIVERSAL_CORE
extern FxPtp *fx_port_menu_ptp(void) __attribute__((weak));
#endif
static FxPtp *mon_ptp(void) {
    if (fx_native_rtos_profile.ptp) return fx_native_rtos_profile.ptp();
#ifdef FX_UNIVERSAL_CORE
    return fx_port_menu_ptp ? fx_port_menu_ptp() : 0;
#else
    return 0;
#endif
}
static int mon_has_mmu_ops(void) {
    int has_attr = fx_native_rtos_profile.mmu_attributes != 0 ||
        (fx_native_rtos_profile.mmu_ctx && fx_native_rtos_profile.spin_try &&
         fx_native_rtos_profile.spin_unlock && fx_native_rtos_profile.ctx_attributes);
    int has_prot = fx_native_rtos_profile.mmu_protect != 0 ||
        (fx_native_rtos_profile.mmu_ctx && fx_native_rtos_profile.spin_try &&
         fx_native_rtos_profile.spin_unlock && fx_native_rtos_profile.ctx_protect);
    return has_attr && has_prot && fx_native_rtos_profile.mmu_invalidate != 0;
}
static uint64_t translate(uint64_t address,int write) {
    return fx_translation_probe(address,write?FX_TRANSLATE_EL1_WRITE:FX_TRANSLATE_EL1_READ);
}
static int probe_range(uint64_t address,uint32_t count,int write,uint64_t *failed_par) {
    if(!count || address>UINT64_MAX-count)return 0;
    uint64_t first=address&~UINT64_C(4095);
    uint64_t last=(address+(uint64_t)(count-1u))&~UINT64_C(4095);
    for(uint64_t page=first;;page+=4096u) {
        uint64_t p=translate(page,write);
        if(p&1u){if(failed_par)*failed_par=p;return 0;}
        if(page==last)break;
    }
    return 1;
}
/* Debug access is unqualified on memory type/region (MMIO/SRAM/XIP/DDR all
 * allowed), but still probes EL1 page translation to avoid fatal Data Aborts. */
int fx_rtos_read(uint64_t address,uint32_t count,uint8_t *out,uint64_t *par) {
    if(!out || !par || !count || count>FX_PTP_MAX_PAYLOAD-16u || address>UINT64_MAX-count)return 0;
    *par=0;
    if(!probe_range(address,count,0,par))return 0;
    const volatile uint8_t *source=(const volatile uint8_t *)(uintptr_t)address;
    for(uint32_t i=0;i<count;++i)out[i]=source[i];
    return 1;
}
uint32_t fx_rtos_debug(const uint8_t *in,uint32_t bytes,uint8_t *out,uint32_t *n) {
    if(bytes<4u)return FX_PTP_ARGUMENT;
    uint32_t op=fx_ptp_get32(in);in+=4u;bytes-=4u;
    if(op==0u) {
        if(bytes)return FX_PTP_ARGUMENT;
        uint64_t r[10];
        __asm__ volatile("mrs %0,CurrentEL; mrs %1,daif; mrs %2,ttbr0_el1; mrs %3,ttbr1_el1;"
            "mrs %4,tcr_el1; mrs %5,mair_el1; mrs %6,vbar_el1; mrs %7,tpidrro_el0;"
            "mrs %8,cntpct_el0; mrs %9,cntfrq_el0"
            :"=r"(r[0]),"=r"(r[1]),"=r"(r[2]),"=r"(r[3]),"=r"(r[4]),
             "=r"(r[5]),"=r"(r[6]),"=r"(r[7]),"=r"(r[8]),"=r"(r[9])::"memory");
        memset(out,0,96u);memcpy(out,"FXT1",4u);fx_ptp_put32(out+4,1u);
        uint32_t caps=63u|128u; /* bit 7: op=10 recover + op=11/12 AAPCS64 ext call & result */
        if(fx_native_rtos_profile.allocate && fx_native_rtos_profile.release &&
           mon_has_mmu_ops())caps|=64u; /* op=9 programmable binary loader */
        fx_ptp_put32(out+8,caps);
        for(uint32_t i=0;i<10u;++i)fx_ptp_put64(out+16u+i*8u,r[i]);
        *n=96u;return FX_PTP_OK;
    }
    if(op==1u) {
        if(bytes!=12u || fx_ptp_get32(in+8)>1u)return FX_PTP_ARGUMENT;
        fx_ptp_put64(out,translate(fx_ptp_get64(in),(int)fx_ptp_get32(in+8)));
        *n=8u;return FX_PTP_OK;
    }
    if(op==2u || op==3u) {
        if(bytes<12u)return FX_PTP_ARGUMENT;
        FxPtp *ptp_cur=mon_ptp();
        uint32_t p_lim=ptp_cur?fx_ptp_payload_limit(ptp_cur):FX_PTP_PAYLOAD;
        uint32_t max_rw=p_lim>16u?p_lim-16u:0u;
        uint64_t address=fx_ptp_get64(in);uint32_t count=fx_ptp_get32(in+8);
        if(count>max_rw || (op==2u?bytes!=12u:bytes!=12u+count))return FX_PTP_ARGUMENT;
        if(count && !probe_range(address,count,op==3u,NULL))return FX_PTP_ARGUMENT;
        /* Natural-width volatile accesses preserve 32/64-bit MMIO bus width
         * while avoiding compiler-generated overreads on unaligned ranges. */
        if(op==2u) {
            if((address&7u)==0u && count==8u) {
                fx_ptp_put64(out,*(const volatile uint64_t *)(uintptr_t)address);
            } else if((address&3u)==0u && (count&3u)==0u) {
                const volatile uint32_t *m=(const volatile uint32_t *)(uintptr_t)address;
                for(uint32_t i=0u;i<count;i+=4u)fx_ptp_put32(out+i,m[i>>2u]);
            } else if((address&1u)==0u && (count&1u)==0u) {
                const volatile uint16_t *m=(const volatile uint16_t *)(uintptr_t)address;
                for(uint32_t i=0u;i<count;i+=2u) {
                    uint16_t v=m[i>>1u];out[i]=(uint8_t)v;out[i+1u]=(uint8_t)(v>>8u);
                }
            } else {
                const volatile uint8_t *m=(const volatile uint8_t *)(uintptr_t)address;
                for(uint32_t i=0u;i<count;++i)out[i]=m[i];
            }
            *n=count;
        } else {
            if((address&7u)==0u && count==8u) {
                *(volatile uint64_t *)(uintptr_t)address=fx_ptp_get64(in+12u);
            } else if((address&3u)==0u && (count&3u)==0u) {
                volatile uint32_t *m=(volatile uint32_t *)(uintptr_t)address;
                for(uint32_t i=0u;i<count;i+=4u)m[i>>2u]=fx_ptp_get32(in+12u+i);
            } else if((address&1u)==0u && (count&1u)==0u) {
                volatile uint16_t *m=(volatile uint16_t *)(uintptr_t)address;
                for(uint32_t i=0u;i<count;i+=2u)
                    m[i>>1u]=(uint16_t)((uint16_t)in[12u+i]|((uint16_t)in[13u+i]<<8u));
            } else {
                volatile uint8_t *m=(volatile uint8_t *)(uintptr_t)address;
                for(uint32_t i=0u;i<count;++i)m[i]=in[12u+i];
            }
            __asm__ volatile("dsb sy":::"memory");fx_ptp_put32(out,count);*n=4u;
        }
        return FX_PTP_OK;
    }
    if(op>=4u && op<=FX_RTOS_OP_CALL_EXT_RESULT)return fx_rtos_request(in-4u,bytes+4u,out,n);
    return FX_PTP_UNSUPPORTED;
}
