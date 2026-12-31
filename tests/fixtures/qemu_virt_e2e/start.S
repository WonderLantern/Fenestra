.section .text.boot, "ax"
.global _start
.global secondary_entry
.global psci_cpu_on
.global el1_vectors
.global rtos_nor_cb_tramp
.global rtos_task_exit_tramp
.global rtos_enable_mmu_asm
.global rtos_disable_mmu_asm

_start:
    mrs x0, mpidr_el1
    and x0, x0, #0xff
    cbnz x0, 2f
    msr daifset, #15
    msr spsel, #1
    mov x1, #(3 << 20)
    msr cpacr_el1, x1
    mov x1, #3
    msr cntkctl_el1, x1
    ldr x1, =el1_vectors
    msr vbar_el1, x1
    isb
    ldr x1, =__bss_start
    ldr x2, =__bss_end
1:  cmp x1, x2
    b.hs 3f
    str xzr, [x1], #8
    b 1b
3:  ldr x1, =g_core_stacks
    add x1, x1, #0x10000
    mov sp, x1
    bl kernel_main
2:  wfi
    b 2b

secondary_entry:
    /* x0 = core index (1..3) from PSCI CPU_ON context_id */
    msr daifset, #15
    msr spsel, #1
    mov x19, x0
    mov x1, #(3 << 20)
    msr cpacr_el1, x1
    mov x1, #3
    msr cntkctl_el1, x1
    ldr x1, =el1_vectors
    msr vbar_el1, x1
    isb
    ldr x1, =g_core_stacks
    add x2, x19, #1
    lsl x2, x2, #16
    add sp, x1, x2
    mov x0, x19
    bl secondary_main
4:  wfi
    b 4b

psci_cpu_on:
    hvc #0
    ret

rtos_enable_mmu_asm:
    /* x0 = ttbr0_pa, x1 = tcr, x2 = mair */
    msr mair_el1, x2
    msr tcr_el1, x1
    msr ttbr1_el1, xzr
    dsb sy
    msr ttbr0_el1, x0
    isb
    tlbi vmalle1
    ic iallu
    dsb sy
    isb
    mrs x9, sctlr_el1
    bic x9, x9, #(1 << 1)   /* Clear SCTLR_EL1.A (alignment fault off, stock EXPEED 7) */
    bic x9, x9, #(1 << 19)  /* Clear SCTLR_EL1.WXN */
    orr x9, x9, #(1 << 0)   /* M: MMU enable */
    orr x9, x9, #(1 << 2)   /* C: D-cache enable */
    orr x9, x9, #(1 << 12)  /* I: I-cache enable */
    msr sctlr_el1, x9
    isb
    ret

rtos_disable_mmu_asm:
    dsb sy
    mrs x9, sctlr_el1
    bic x9, x9, #(1 << 0)
    bic x9, x9, #(1 << 2)
    msr sctlr_el1, x9
    isb
    tlbi vmalle1is
    ic ialluis
    dsb sy
    isb
    ret

rtos_nor_cb_tramp:
    stp x29, x30, [sp, #-16]!
    blr x16
    mov x0, #0
    ldp x29, x30, [sp], #16
    ret

rtos_task_exit_tramp:
    brk #0x0ff1
    b rtos_task_exit_tramp

/* Full 848-byte architectural save/restore frame (GPR + sysregs + Q0..Q31/FPCR/FPSR)
 * supporting zero-clobber prologue unwinding AND preemptive/cooperative task switch! */
.macro SAVE_FULL_FRAME vec_id
    sub sp, sp, #848
    stp x0,  x1,  [sp, #0]
    stp x2,  x3,  [sp, #16]
    stp x4,  x5,  [sp, #32]
    stp x6,  x7,  [sp, #48]
    stp x8,  x9,  [sp, #64]
    stp x10, x11, [sp, #80]
    stp x12, x13, [sp, #96]
    stp x14, x15, [sp, #112]
    stp x16, x17, [sp, #128]
    stp x18, x19, [sp, #144]
    stp x20, x21, [sp, #160]
    stp x22, x23, [sp, #176]
    stp x24, x25, [sp, #192]
    stp x26, x27, [sp, #208]
    stp x28, x29, [sp, #224]
    add x0, sp, #848
    stp x30, x0,  [sp, #240]
    mrs x1, sp_el0
    mrs x2, tpidrro_el0
    stp x1, x2,   [sp, #256]
    mrs x1, cpacr_el1
    mov x2, #\vec_id
    stp x1, x2,   [sp, #272]
    /* Enable EL1 FPEN during kernel save/restore so stp q* never traps */
    mov x3, #(3 << 20)
    msr cpacr_el1, x3
    isb
    mrs x1, elr_el1
    mrs x2, spsr_el1
    stp x1, x2,   [sp, #288]
    mrs x1, esr_el1
    mrs x2, far_el1
    stp x1, x2,   [sp, #304]
    mrs x1, fpcr
    mrs x2, fpsr
    stp x1, x2,   [sp, #320]
    add x3, sp, #336
    stp q0,  q1,  [x3, #0]
    stp q2,  q3,  [x3, #32]
    stp q4,  q5,  [x3, #64]
    stp q6,  q7,  [x3, #96]
    stp q8,  q9,  [x3, #128]
    stp q10, q11, [x3, #160]
    stp q12, q13, [x3, #192]
    stp q14, q15, [x3, #224]
    stp q16, q17, [x3, #256]
    stp q18, q19, [x3, #288]
    stp q20, q21, [x3, #320]
    stp q22, q23, [x3, #352]
    stp q24, q25, [x3, #384]
    stp q26, q27, [x3, #416]
    stp q28, q29, [x3, #448]
    stp q30, q31, [x3, #480]
.endm

.macro RESTORE_FULL_FRAME_AND_ERET
    mov sp, x0
    mov x3, #(3 << 20)
    msr cpacr_el1, x3
    isb
    add x3, sp, #336
    ldp q0,  q1,  [x3, #0]
    ldp q2,  q3,  [x3, #32]
    ldp q4,  q5,  [x3, #64]
    ldp q6,  q7,  [x3, #96]
    ldp q8,  q9,  [x3, #128]
    ldp q10, q11, [x3, #160]
    ldp q12, q13, [x3, #192]
    ldp q14, q15, [x3, #224]
    ldp q16, q17, [x3, #256]
    ldp q18, q19, [x3, #288]
    ldp q20, q21, [x3, #320]
    ldp q22, q23, [x3, #352]
    ldp q24, q25, [x3, #384]
    ldp q26, q27, [x3, #416]
    ldp q28, q29, [x3, #448]
    ldp q30, q31, [x3, #480]
    ldp x1, x2,   [sp, #320]
    msr fpcr, x1
    msr fpsr, x2
    ldp x1, x2,   [sp, #256]
    msr sp_el0, x1
    msr tpidrro_el0, x2
    ldp x1, x2,   [sp, #288]
    msr elr_el1, x1
    msr spsr_el1, x2
    ldr x1,       [sp, #272]
    msr cpacr_el1, x1
    isb
    ldp x0,  x1,  [sp, #0]
    ldp x2,  x3,  [sp, #16]
    ldp x4,  x5,  [sp, #32]
    ldp x6,  x7,  [sp, #48]
    ldp x8,  x9,  [sp, #64]
    ldp x10, x11, [sp, #80]
    ldp x12, x13, [sp, #96]
    ldp x14, x15, [sp, #112]
    ldp x16, x17, [sp, #128]
    ldp x18, x19, [sp, #144]
    ldp x20, x21, [sp, #160]
    ldp x22, x23, [sp, #176]
    ldp x24, x25, [sp, #192]
    ldp x26, x27, [sp, #208]
    ldp x28, x29, [sp, #224]
    ldr x30,      [sp, #240]
    add sp, sp, #848
    clrex
    eret
.endm

.balign 2048
el1_vectors:
.macro VEC_SLOT id, target
.balign 128
    b \target
.endm
    VEC_SLOT 0,  vec_unexpected_0
    VEC_SLOT 1,  vec_unexpected_1
    VEC_SLOT 2,  vec_unexpected_2
    VEC_SLOT 3,  vec_unexpected_3
    VEC_SLOT 4,  vec_el1h_sync
    VEC_SLOT 5,  vec_el1h_irq
    VEC_SLOT 6,  vec_unexpected_6
    VEC_SLOT 7,  vec_unexpected_7
    VEC_SLOT 8,  vec_unexpected_8
    VEC_SLOT 9,  vec_unexpected_9
    VEC_SLOT 10, vec_unexpected_10
    VEC_SLOT 11, vec_unexpected_11
    VEC_SLOT 12, vec_unexpected_12
    VEC_SLOT 13, vec_unexpected_13
    VEC_SLOT 14, vec_unexpected_14
    VEC_SLOT 15, vec_unexpected_15

vec_el1h_sync:
    SAVE_FULL_FRAME 4
    mov x0, sp
    bl el1_sync_handler
    RESTORE_FULL_FRAME_AND_ERET

vec_el1h_irq:
    SAVE_FULL_FRAME 5
    mov x0, sp
    bl el1_irq_handler
    RESTORE_FULL_FRAME_AND_ERET

.macro DEF_UNEXP id
vec_unexpected_\id:
    SAVE_FULL_FRAME \id
    mov x0, sp
    bl el1_unexpected_handler
    RESTORE_FULL_FRAME_AND_ERET
.endm
    DEF_UNEXP 0
    DEF_UNEXP 1
    DEF_UNEXP 2
    DEF_UNEXP 3
    DEF_UNEXP 6
    DEF_UNEXP 7
    DEF_UNEXP 8
    DEF_UNEXP 9
    DEF_UNEXP 10
    DEF_UNEXP 11
    DEF_UNEXP 12
    DEF_UNEXP 13
    DEF_UNEXP 14
    DEF_UNEXP 15
