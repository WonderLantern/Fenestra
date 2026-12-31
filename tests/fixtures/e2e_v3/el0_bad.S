.text
.global fenestra_module_entry
.type fenestra_module_entry,%function
fenestra_module_entry:
    svc #0xdead
    mov w0, #0
    ret
