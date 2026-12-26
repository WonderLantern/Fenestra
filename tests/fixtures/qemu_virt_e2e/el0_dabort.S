.text
.global fenestra_module_entry
.type fenestra_module_entry,%function
fenestra_module_entry:
    /* Deliberate unauthorized EL0 read of EL1 Boot Control VA 0x401ff000.
     * Must raise real hardware Lower-EL Data Abort (ESR_EL1.EC == 0x24,
     * FAR_EL1 == 0x401ff000) and be cleanly isolated by fx_port_private_exception. */
    movz x9, #0x401f, lsl #16
    movk x9, #0xf000
    ldr  w0, [x9]
    ret
