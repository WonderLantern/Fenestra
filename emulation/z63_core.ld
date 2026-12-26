ENTRY(fx_z63_menu_page)
SECTIONS {
    . = 0x401a0000;
    __fx_core_code_begin = .;
    .text : { *(.text*) }
    .rodata : { *(.rodata*) *(.data.rel.ro*) *(.got*) }
    .data : { *(.data*) }
    .bss : { *(.bss*) *(COMMON) }
    __fx_core_code_end = .;
    /* ld.lld resolves PROVIDE in CLI order: --defsym=__fx_code_limit=... must precede -T. */
    PROVIDE(__fx_code_limit = 0x401ff000);
    ASSERT(. <= __fx_code_limit, "Z6III original RX padding exhausted")
    ASSERT(SIZEOF(.data) == 0, "Core must not contain writable static data")
    ASSERT(SIZEOF(.bss) == 0, "Core must use owned heap RAM")
    /DISCARD/ : { *(.comment) *(.eh_frame*) *(.note*) }
}
