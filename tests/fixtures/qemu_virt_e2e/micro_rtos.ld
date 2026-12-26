ENTRY(_start)
SECTIONS {
  . = 0x4c000000;
  .text : {
    *(.text.boot)
    *(.text*)
  }
  .rodata : {
    . = ALIGN(16);
    *(.rodata*)
  }
  .data : {
    . = ALIGN(16);
    *(.data*)
  }
  .bss (NOLOAD) : {
    . = ALIGN(64);
    __bss_start = .;
    *(.bss*)
    *(COMMON)
    . = ALIGN(64);
    __bss_end = .;
  }
  . = ALIGN(4096);
  __kernel_end = .;
}
