/* Shared AArch64 displaced-instruction trampoline macro for camera ports. */
.macro FX_PORT_DISPLACED_TRAMP sym,incfile,cont
.global \sym
.type \sym,%function
\sym:
.include "\incfile"
    ldr x16,.L_fx_tramp_\@
    br x16
    .balign 8
.L_fx_tramp_\@:
    .quad \cont
.endm
