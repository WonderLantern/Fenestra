ENTRY(fenestra_native_entry)
SECTIONS {
  . = 0x0;
  .text : { *(.text*) *(.rodata*) } :rx
  . = ALIGN(4096);
  .init_array : { KEEP(*(.init_array*)) } :rw
  .data : { *(.data*) } :rw
  .dynamic : { *(.dynamic) } :rw :dyn
  .rela.dyn : { *(.rela.*) } :rw
  .bss : { *(.bss*) *(COMMON) } :rw
}
PHDRS {
  rx PT_LOAD FLAGS(5);
  rw PT_LOAD FLAGS(6);
  dyn PT_DYNAMIC FLAGS(6);
}
