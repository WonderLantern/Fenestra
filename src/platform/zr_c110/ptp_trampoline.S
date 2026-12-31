/* Displaced instructions are verified against the pinned ZR image at build time.
 * x16 is an AAPCS64 scratch register. Original arguments and LR are retained. */
#include "zr_target_addrs.h"
.text
.global fx_c110_ptp_original_lookup
.type fx_c110_ptp_original_lookup,%function
fx_c110_ptp_original_lookup:
#include "fx_c110_ptp_original_lookup.inc"
    ldr x16,1f
    br x16
    .balign 8
1:  .quad FX_ZR_PTP_LOOKUP_CONT
.global fx_c110_ptp_original_session
.type fx_c110_ptp_original_session,%function
fx_c110_ptp_original_session:
#include "fx_c110_ptp_original_session.inc"
    ldr x16,2f
    br x16
    .balign 8
2:  .quad FX_ZR_PTP_SESSION_CONT
.global fx_c110_ptp_original_operations
.type fx_c110_ptp_original_operations,%function
fx_c110_ptp_original_operations:
#include "fx_c110_ptp_original_operations.inc"
    ldr x16,3f
    br x16
    .balign 8
3:  .quad FX_ZR_PTP_OPS_CONT
