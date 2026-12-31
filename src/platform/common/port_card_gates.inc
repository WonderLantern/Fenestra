/* Shared AArch64 PIE card-port header, NOR/MMU/Safe-Format/NVM gates, and
 * route gate macros (Track B6). Replaces string-concatenated assembly in
 * host/build_card_fenestra.py with version-controlled macro definitions. */

.macro FX_CARD_PORT_HEADER_BEGIN magic,abi,hdr_size
.section .fx_card_header,"aw",%progbits
.p2align 3
.word \magic,\abi,\hdr_size,0
.endm

.macro FX_CARD_PORT_HEADER_TAIL dispatch_sym
.word 0,0,0,0,0,0,0,0
.quad fx_card_port_install,fx_card_port_attach,\dispatch_sym
.endm

.macro FX_CARD_PORT_PHASE_AND_TEXT
.section .data.fx_card_port_phase,"aw",%progbits
.p2align 2
.global fx_card_port_phase
fx_card_port_phase:
.word 0
.section .text.card_port_routes,"ax",%progbits
.endm

.macro FX_CARD_NOR_POINTER_GATE gate_name,target_addr
.p2align 2
.global \gate_name
\gate_name:
    stp x19,x30,[sp,#-16]!
    mov w19,w0
    ldr x16,.L_\gate_name\()_reader
    blr x16
    sub sp,sp,#160
    stp x1,x2,[sp,#0]
    stp x3,x4,[sp,#16]
    stp x5,x6,[sp,#32]
    stp x7,x8,[sp,#48]
    stp x9,x10,[sp,#64]
    stp x11,x12,[sp,#80]
    stp x13,x14,[sp,#96]
    stp x15,x16,[sp,#112]
    stp x17,x18,[sp,#128]
    mrs x16,nzcv
    str x16,[sp,#144]
    mov x1,x0
    mov w0,w19
    bl fx_native_nor_redirect_pointer
    ldr x16,[sp,#144]
    msr nzcv,x16
    ldp x1,x2,[sp,#0]
    ldp x3,x4,[sp,#16]
    ldp x5,x6,[sp,#32]
    ldp x7,x8,[sp,#48]
    ldp x9,x10,[sp,#64]
    ldp x11,x12,[sp,#80]
    ldp x13,x14,[sp,#96]
    ldp x15,x16,[sp,#112]
    ldp x17,x18,[sp,#128]
    add sp,sp,#160
    ldp x19,x30,[sp],#16
    ret
    .balign 8
.L_\gate_name\()_reader:
    .quad \target_addr
.endm

.macro FX_CARD_NOR_COPY_SUBMIT_GATE before_inst,next_addr,alloc_fn,release_fn,ram0,ram1,ram2,ram3,code_begin,nor_end,xlate_fn
.p2align 2
.global fx_card_nor_copy_submit_gate
fx_card_nor_copy_submit_gate:
    adrp x5,fx_card_nor_copy_submit_profile
    add x5,x5,:lo12:fx_card_nor_copy_submit_profile
    b fx_native_nor_copy_submit
.p2align 2
fx_card_nor_copy_submit_original:
    .inst \before_inst
    ldr x16,.L_copy_submit_tail
    br x16
    .balign 8
.L_copy_submit_tail:
    .quad \next_addr
.section .data.rel.ro.card_nor_copy,"aw",%progbits
.p2align 3
fx_card_nor_copy_submit_profile:
    .quad fx_card_nor_copy_submit_original,\alloc_fn,\release_fn,0,0
    .quad \ram0,\ram1,\ram2,\ram3,\code_begin,\nor_end,\xlate_fn
.section .text.card_port_routes,"ax",%progbits
.endm

.macro FX_CARD_NOR_CALLBACK_GATE
.p2align 2
.global fx_card_nor_callback_gate
fx_card_nor_callback_gate:
    adrp x1,fx_card_nor_cpu_profile
    add x1,x1,:lo12:fx_card_nor_cpu_profile
    b fx_native_nor_callback_wrapper
.endm

.macro FX_CARD_NOR_MMU_GATE kind,before_inst,next_addr
.p2align 2
.global fx_card_nor_mmu_\kind\()_gate
fx_card_nor_mmu_\kind\()_gate:
    stp x29,x30,[sp,#-96]!
    stp x19,x20,[sp,#16]
    stp x0,x1,[sp,#32]
    stp x2,x3,[sp,#48]
    stp x4,x5,[sp,#64]
    stp x6,x7,[sp,#80]
    mov x1,x0
    adrp x0,fx_card_nor_cpu_profile
    add x0,x0,:lo12:fx_card_nor_cpu_profile
    bl fx_native_nor_mmu_enter
    mov x19,x0
    tbnz x19,#63,fx_card_nor_mmu_\kind\()_gate_fail
    ldp x0,x1,[sp,#32]
    ldp x2,x3,[sp,#48]
    ldp x4,x5,[sp,#64]
    ldp x6,x7,[sp,#80]
    bl fx_card_nor_mmu_\kind\()_original
    mov x20,x0
    mov x0,x19
    adrp x1,fx_card_nor_cpu_profile
    add x1,x1,:lo12:fx_card_nor_cpu_profile
    ldr x2,[sp,#32]
    bl fx_native_nor_mmu_leave
    cmp x0,#0
    csel x0,x20,x0,eq
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#96
    ret
fx_card_nor_mmu_\kind\()_gate_fail:
    mov x0,x19
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#96
    ret
.p2align 2
fx_card_nor_mmu_\kind\()_original:
    .inst \before_inst
    ldr x16,.L_fx_card_nor_mmu_\kind\()_original_tail
    br x16
    .balign 8
.L_fx_card_nor_mmu_\kind\()_original_tail:
    .quad \next_addr
.endm

.macro FX_CARD_SAFE_FORMAT_GATE gate_name,before_inst,next_addr
.p2align 2
.global \gate_name
\gate_name:
    stp x29,x30,[sp,#-96]!
    stp x0,x1,[sp,#16]
    stp x2,x3,[sp,#32]
    stp x4,x5,[sp,#48]
    stp x6,x7,[sp,#64]
    str wzr,[sp,#80]
    add x1,sp,#80
    bl fx_card_port_safe_format
    cbz w0,\gate_name\()_pass
    ldr w0,[sp,#80]
    ldp x29,x30,[sp],#96
    ret
\gate_name\()_pass:
    ldp x0,x1,[sp,#16]
    ldp x2,x3,[sp,#32]
    ldp x4,x5,[sp,#48]
    ldp x6,x7,[sp,#64]
    ldp x29,x30,[sp],#96
    .inst \before_inst
    ldr x16,.L_\gate_name\()_tail
    br x16
    .balign 8
.L_\gate_name\()_tail:
    .quad \next_addr
.endm

.macro FX_CARD_NVM_WRITE_GATE gate_name,op_imm,before_inst,next_addr
.p2align 2
.global \gate_name
\gate_name:
    stp x29,x30,[sp,#-80]!
    stp x0,x1,[sp,#16]
    stp x2,x3,[sp,#32]
    stp x4,x5,[sp,#48]
    stp x6,x7,[sp,#64]
    mov w3,w2
    mov x2,x1
    mov w1,w0
    mov w0,#\op_imm
    mov w4,#0
    bl fx_card_port_nvm_gate
    cbz w0,\gate_name\()_pass
    mov w0,#1
    ldp x29,x30,[sp],#80
    ret
\gate_name\()_pass:
    ldp x0,x1,[sp,#16]
    ldp x2,x3,[sp,#32]
    ldp x4,x5,[sp,#48]
    ldp x6,x7,[sp,#64]
    ldp x29,x30,[sp],#80
    .inst \before_inst
    ldr x16,.L_\gate_name\()_tail
    br x16
    .balign 8
.L_\gate_name\()_tail:
    .quad \next_addr
.endm

.macro FX_CARD_NVM_READ_SCHEMA_GATE before_inst,next_addr
.p2align 2
.global fx_card_nvm_read_schema_gate
fx_card_nvm_read_schema_gate:
    stp x29,x30,[sp,#-96]!
    stp x19,x20,[sp,#16]
    stp x0,x1,[sp,#32]
    stp x2,x3,[sp,#48]
    stp x4,x5,[sp,#64]
    stp x6,x7,[sp,#80]
    mov w1,w0
    mov w0,#3
    mov x2,#0
    mov w3,#0
    mov w4,#0
    bl fx_card_port_nvm_gate
    cbnz w0,fx_card_nvm_read_schema_erased
    ldp x0,x1,[sp,#32]
    ldp x2,x3,[sp,#48]
    ldp x4,x5,[sp,#64]
    ldp x6,x7,[sp,#80]
    mov w19,w0
    mov x20,x1
    bl fx_card_nvm_read_schema_original
    mov w3,w0
    mov x2,x20
    mov w1,w19
    mov w0,#4
    mov w4,#0
    bl fx_card_port_nvm_gate
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#96
    ret
fx_card_nvm_read_schema_erased:
    mov w0,#0
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#96
    ret
.p2align 2
fx_card_nvm_read_schema_original:
    .inst \before_inst
    ldr x16,.L_fx_card_nvm_read_schema_tail
    br x16
    .balign 8
.L_fx_card_nvm_read_schema_tail:
    .quad \next_addr
.endm

.macro FX_CARD_NVM_READ_BLOCK_GATE before_inst,next_addr
.p2align 2
.global fx_card_nvm_read_block_gate
fx_card_nvm_read_block_gate:
    stp x29,x30,[sp,#-112]!
    stp x19,x20,[sp,#16]
    stp x21,x22,[sp,#32]
    stp x0,x1,[sp,#48]
    stp x2,x3,[sp,#64]
    stp x4,x5,[sp,#80]
    stp x6,x7,[sp,#96]
    mov w1,w0
    mov w0,#3
    mov x2,#0
    mov w3,#0
    mov w4,#0
    bl fx_card_port_nvm_gate
    cbnz w0,fx_card_nvm_read_block_erased
    ldp x0,x1,[sp,#48]
    ldp x2,x3,[sp,#64]
    ldp x4,x5,[sp,#80]
    ldp x6,x7,[sp,#96]
    mov w19,w0
    mov x20,x1
    mov w21,w2
    bl fx_card_nvm_read_block_original
    mov w4,w0
    mov w3,w21
    mov x2,x20
    mov w1,w19
    mov w0,#5
    bl fx_card_port_nvm_gate
    ldp x21,x22,[sp,#32]
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#112
    ret
fx_card_nvm_read_block_erased:
    mov w0,#0
    ldp x21,x22,[sp,#32]
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#112
    ret
.p2align 2
fx_card_nvm_read_block_original:
    .inst \before_inst
    ldr x16,.L_fx_card_nvm_read_block_tail
    br x16
    .balign 8
.L_fx_card_nvm_read_block_tail:
    .quad \next_addr
.endm

.macro FX_CARD_NOR_CPU_PROTECTED_BEGIN
.section .rodata.card_nor_cpu_protected,"a",%progbits
.p2align 3
fx_card_nor_cpu_protected:
.endm

.macro FX_CARD_NOR_CPU_PROTECTED_PAIR begin_addr,end_addr
.quad \begin_addr,\end_addr
.endm

.macro FX_CARD_NOR_CPU_PROFILE_BEGIN
.section .data.rel.ro.card_nor_cpu,"aw",%progbits
.p2align 3
.global fx_card_nor_cpu_profile
fx_card_nor_cpu_profile:
.endm

.macro FX_CARD_NOR_CPU_PROFILE_END ram0,ram1,code_begin,code_end,prot_count
.quad \ram0,\ram1,\code_begin,\code_end
.quad fx_card_nor_cpu_protected
.word \prot_count,0
.section .text.card_port_routes,"ax",%progbits
.endm

.macro FX_CARD_PORT_U64_ITEM val
.quad \val
.endm

.macro FX_CARD_ROUTE_GATE_PREFIX label,extension_sym
.p2align 2
.global \label
\label:
    adrp x16,fx_card_port_phase
    add x16,x16,:lo12:fx_card_port_phase
    ldar w17,[x16]
    cbz w17,\label\()_off
    ldp x16,x17,[sp],#16
    b \extension_sym
\label\()_off:
    ldp x16,x17,[sp],#16
.endm

.macro FX_CARD_ROUTE_BOOT_FALLBACK label,loader_addr
    ldr x16,\label\()_loader
    br x16
    .balign 8
\label\()_loader:
    .quad \loader_addr
.endm

.macro FX_CARD_ROUTE_TABLE_BEGIN
.section .data.rel.ro.card_port_routes,"aw",%progbits
.p2align 3
.global fx_card_port_routes
fx_card_port_routes:
.endm

.macro FX_CARD_ROUTE_ROW label,site_addr,before_word,link_flag
.quad \label
.word \site_addr,\before_word,\link_flag,0
.endm
