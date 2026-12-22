#include "zr_target_addrs.h"
.text
.global fx_c110_vg_create_path
.type fx_c110_vg_create_path,%function
fx_c110_vg_create_path:
    ldr x0,=FX_ZR_VG_CREATE_PATH
    b fx_native_vg_create_path
.size fx_c110_vg_create_path,.-fx_c110_vg_create_path
