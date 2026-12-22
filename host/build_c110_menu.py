"""Compile native C1.10 Fenestra hooks; no update envelope is produced.

Test-only storage and fault variants remain explicitly isolated. Native capture
builds require separate exact-image release evidence before packaging. The
official-image builder, not an analysis capture, supplies the update body.
"""
import hashlib
import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from compiler_dependencies import dependencies,identity_configuration,finalize_identity
from file_io import prepare_output_dir,resolve_source_path
from platform_profiles import native_optimization

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'emulation'))
BASE, CODE = 0x40160000, 0x401a0000
SOURCE_SHA = "7d81293b5a793f034f15c31554e0ca7b552847da8d15055eec33541c3a509957"
HOOKS = {0x403638e4:"fx_c110_ptp_operations",0x40e05710:"fx_c110_rtos_printf",0x403e876c:"fx_c110_menu_page",0x4033a66c:"fx_c110_menu_text",
         0x40838be0:"fx_c110_ptp_lookup",0x40837610:"fx_c110_ptp_session",0x40f760e4:"fx_c110_system_dispatch",
         0x403bba78:"fx_c110_menu_navigate"}
PTP_PREIMAGES = {1089954020: ('fx_c110_system_original', '90f0a19094d99d64fd16a94f4a89813b33637eea1a3d08c22a65f1f7368de5ec'), 1082362848: ('fx_c110_ptp_original_lookup', 'f47b89bdeedc4a5c216c5c1bd833b83f57d1b2f232b335e8ed4cfbbd6f2d2477'), 1077295332: ('fx_c110_ptp_original_operations', 'de1533bb4fe111cba176aba3e901507841132aefd0bb24e99ca4d220a9c53152'), 1088444176: ('fx_c110_rtos_original_printf', '585fb7ac1c615998370691881324ac9f1c8fa418cf389a678404477742e2351b'), 1082357264: ('fx_c110_ptp_original_session', 'df6cd9a80a4454c33b19866700c6daaf13cf823ce204d6565a21959ed055c079'), 1077656184: ('fx_c110_navigate_original', 'b977c8ce11c04e2613c89387b4aecbe8ecb14caa0cef71eacd4c08ac254563a5')}
ZR_TARGET_HOOKS = {
    'zr-c110': (HOOKS, PTP_PREIMAGES),
    'zr-c200': (
        {0x40363a68:'fx_c110_ptp_operations',0x40e05710:'fx_c110_rtos_printf',0x403e8a24:'fx_c110_menu_page',0x4033a7a0:'fx_c110_menu_text',
         0x4083a960:'fx_c110_ptp_lookup',0x40839390:'fx_c110_ptp_session',0x40f777fc:'fx_c110_system_dispatch',
         0x403bbd20:'fx_c110_menu_navigate'},
        {0x40363a68:('fx_c110_ptp_original_operations','de1533bb4fe111cba176aba3e901507841132aefd0bb24e99ca4d220a9c53152'),
         0x403bbd20:('fx_c110_navigate_original','b977c8ce11c04e2613c89387b4aecbe8ecb14caa0cef71eacd4c08ac254563a5'),
         0x40839390:('fx_c110_ptp_original_session','7e3b0e1bf846dfaa7830388e32b6a260669e4bde7eaf5128387b0c05ace1fe06'),
         0x4083a960:('fx_c110_ptp_original_lookup','b073dfdf796de7cdaba804aad4fd0a9971bc37603b0637b49a5fda0d30ca8747'),
         0x40e05710:('fx_c110_rtos_original_printf','585fb7ac1c615998370691881324ac9f1c8fa418cf389a678404477742e2351b'),
         0x40f777fc:('fx_c110_system_original','90f0a19094d99d64fd16a94f4a89813b33637eea1a3d08c22a65f1f7368de5ec')},
    ),
}
ZR_ADDR_MAPS = {
    'zr-c110': dict(
        MODEL_STR='Nikon ZR', VERSION_STR='C 1.10', USB_VER_STR='C1.10', RECORD_ID=110,
        SYS_DISPATCH_CONT=0x40f760f4, NAVIGATE_CONT=0x403bba88,
        PTP_LOOKUP_CONT=0x40838bf0, PTP_SESSION_CONT=0x40837620,
        PTP_OPS_CONT=0x403638f4, RTOS_PRINTF_CONT=0x40e05720, VG_CREATE_PATH=0x40252f0c,
        HEAP_ALLOC=0x40f41084, HEAP_FREE=0x40f410c4,
        TASK_CREATE=0x4018507c, TASK_RESUME=0x401855f8, TASK_DELAY=0x40187b18,
        CARD_OPEN=0x402e883c, CARD_READ=0x402e8a0c, CARD_WRITE=0x402e8ad0, CARD_CLOSE=0x402e889c,
        CARD_DIR_OPEN=0x402e8fb8, CARD_DIR_NEXT=0x402e9068, CARD_DIR_CLOSE=0x402e90b8,
        STRLEN=0x41486740, SVC_GEOM_BASE=0xa02c54178,
        PTP_BUF_FN=0x408391d0, PTP_LEN_FN=0x4083920c, PTP_HDR_FN=0x408392b4,
        PTP_SEND_FN=0x408392c0, PTP_RECV_FN=0x408395b0,
        PTP_STATE_PTR=0xa055be684, PTP_RESP_BUF=0xa055bef50,
        USB_READY_PTR=0xa030610c4, USB_ADDR_PTR=0xa03062b98, USB_STATE_PTR=0xa03062ba0,
        USB_CHAN_PTR=0xa03062530, USB_BASE_PTR=0xa03060230,
        USB_IPC_START=0xa15c00000, USB_IPC_END=0xa16c10000,
        USB_SEND_FN=0x40ea5afc, USB_ALLOC_FN=0x40ea6554, USB_FREE_FN=0x40ea6704, USB_SUBMIT_FN=0x40ea6880,
        USB_HELPER1_FN=0x4147f550, USB_HELPER2_FN=0x4147f610, USB_HELPER3_FN=0x4147efe8, USB_HELPER4_FN=0x4147e5e0,
        OBS_SEG0=0xa02b6f4c8, OBS_SEG1=0xa057b2250, OBS_SEG2=0xa03df3d8c, OBS_SEG3=0xa02be8df8,
        OBS_SEG4=0xa03df2938, OBS_SEG5=0xa03def068, OBS_SEG6=0xa057b0a20, OBS_SEG7=0xa057b0eec,
        OBS_MGR_ENTRY=0x41239374,
        MMU_CTX=0xa059aa3a0, SPIN_TRY=0x40173c60, SPIN_UNLOCK=0x40173d04,
        MMU_CTX_PROTECT=0x401731c0, MMU_CTX_ATTR=0x40173104, MMU_INVAL_ALL=0x4016f1d0,
        RTOS_PUTS=0x40e018a8, RTOS_VSNPRINTF=0x4016a918,
        UI_CUR_PAGE=0x403e8e8c, UI_POLL=0x403e429c, UI_WAIT=0x403e4418,
        UI_EV_GROUP=0x403e8a5c, UI_EV_SET=0x403e8b28,
        GUI_MUTEX=0xa034e7200, GUI_LOCK=0x40f40c30, GUI_UNLOCK=0x40f40bdc, CUR_VIEW_PTR=0xa0343b8b8,
        GUI_MARK_DIRTY=0x40401060, GUI_DRAW_BODY=0x40331e74, GUI_EXT_DRAW_BODY=0x40335d6c,
        GUI_COMPOUND_DRAW=0x4032fd24, GUI_COMPOUND2_DRAW=0x403353f0, GUI_ROW_DRAW=0x4032b258,
        GUI_LIST_COUNT=0x40e7aaa4, GUI_LIST_BEGIN=0x40e7ae54, GUI_LIST_NEXT=0x40e7ac10, GUI_LIST_ADD=0x40e7c614,
        GUI_OBJ_DISABLED=0x40401090, GUI_OBJ_CONTENT=0x404010d0, GUI_OBJ_VISIBLE=0x404010b0,
        GUI_TEXT_CACHE_REL=0x40337eec, GUI_TEXT_ALIGN=0x404012a4, GUI_TEXT_MEASURE=0x4032a618,
        GUI_BOUNDS_GET=0x4032a4f4, GUI_OBJ_DISPATCH=0x40332694, GUI_DIRTY_CANVAS=0x40406418,
        GUI_GLOBAL_TARGET=0x404005a0, GUI_DRAW_REFRESH=0x40404684,
        GUI_BASE_INIT=0x4032a554, GUI_BIND_TARGET=0x4032a590, GUI_TARGET_DIMS=0x4032a5c0,
        GUI_GET_VISIBLE=0x4040107c, GUI_SET_VISIBLE=0x40401070,
        GUI_OBJ_INSERT=0x4040032c, GUI_OBJ_REMOVE=0x40400334, GUI_FIND_ROW=0x40400330,
        GUI_CONST_PAINT_RECT=0x40336200, GUI_GLOBAL_SURF=0x403a3f0c, GUI_SURF_INIT=0x40335cd4,
        GUI_CUR_DEV=0x4040148c, GUI_TARGET_EN_GET=0x4034d4cc, GUI_TARGET_EN_SET=0x4034d49c,
        GUI_GFX_ACQUIRE=0x4032a0c4, GUI_GFX_RELEASE=0x4032a0c8, GUI_BACKING_RECT=0x4034d85c,
        GUI_COMP_SUBMIT=0x403ff6b0, GUI_COMP_CTX=0x403ff64c,
        GUI_RGBA_FLOAT=0x402f380c, GUI_TRANS_CLEAR=0x40336adc,
        GUI_VIEW_ID=0x4039dca4, GUI_VIEW_STATE=0x4039dc60,
        VG_APPEND_PATH=0x4025321c, VG_CLEAR=0x40252e8c, VG_CLEAR_PATH=0x40252fb0,
        VG_CREATE_PAINT=0x40253998, VG_DESTROY_PAINT=0x40253a04, VG_DESTROY_PATH=0x4025301c,
        VG_DRAW_PATH=0x402538fc, VG_GET_ERROR=0x402517fc, VG_GET_PAINT=0x40253b2c,
        VG_GET_FV=0x40251ae8, VG_GET_I=0x40251a84, VG_SET_PAINT=0x40253a74,
        VG_SET_PARAM_FV=0x40251f34, VG_SET_PARAM_I=0x40251db8, VG_SET_FV=0x40251908, VG_SET_I=0x402518a8,
        VG_CREATE_IMG=0x40253d10, VG_DESTROY_IMG=0x40253e40, VG_IMG_SUBDATA=0x40253f74,
        VG_DRAW_IMG=0x4025449c, VG_LOAD_MATRIX=0x40252a68, VG_GET_MATRIX=0x40252ac0,
        VG_GET_PIXELS=0x40254730, VG_SET_PIXELS=0x40254534,
        ED_CB_2B4=0x4052e158, ED_CB_2B5=0x4052e15c, ED_CB_2B6=0x4052e160, ED_CB_2B7=0x4052e164,
        ED_CB_2BC=0x4052e1ac, ED_CB_2CE=0x4052e170, ED_CB_2CF=0x4052e174, ED_CB_2E2=0x4052e1b0,
        ED_CB_334=0x4052e1b8, ED_CB_336=0x4052e1bc, ED_COND=0x403be3d4,
        ED_TEMPLATE=0xa02927188, ED_INIT=0x40641f9c, ED_READ=0x40644098, ED_READY=0x405341f4, ED_TRANS=0x403bea80,
        RDR_TITLE_A=0x40333038, RDR_TITLE_B=0x40330b98,
        LAY_0=0x403bc3c8, LAY_1=0x403bc4dc, LAY_2=0x403bc630, LAY_3=0x403bc444,
        LAY_4=0x403badb4, LAY_5=0x403bb078, LAY_6=0x403bc924, LAY_7=0x403bb2cc,
        DIALOG_DESC=0xa028d2b30, DIALOG_ROWS=0x43d3075c, PAGE_EVENT_CB2=0x403be9b4,
        EV_2B4=0x2b4, EV_2B5=0x2b5, EV_2B6=0x2b6, EV_2B7=0x2b7, EV_2BC=0x2bc,
        EV_2CE=0x2ce, EV_2CF=0x2cf, EV_2D0=0x2d0, EV_2D1=0x2d1, EV_2DF=0x2df,
        EV_2E2=0x2e2, EV_334=0x334, EV_336=0x336, EV_END=0x3fd,
        ED_ACCEPT=736, ED_CANCEL=687, ED_BACK=824,
    ),
    'zr-c200': dict(
        MODEL_STR='Nikon ZR', VERSION_STR='C 2.00', USB_VER_STR='C2.00', RECORD_ID=200,
        SYS_DISPATCH_CONT=0x40f7780c, NAVIGATE_CONT=0x403bbd30,
        PTP_LOOKUP_CONT=0x4083a970, PTP_SESSION_CONT=0x408393a0,
        PTP_OPS_CONT=0x40363a78, RTOS_PRINTF_CONT=0x40e05720, VG_CREATE_PATH=0x40252f0c,
        HEAP_ALLOC=0x40f4135c, HEAP_FREE=0x40f4139c,
        TASK_CREATE=0x4018507c, TASK_RESUME=0x401855f8, TASK_DELAY=0x40187b18,
        CARD_OPEN=0x402e88e4, CARD_READ=0x402e8afc, CARD_WRITE=0x402e8bc0, CARD_CLOSE=0x402e898c,
        CARD_DIR_OPEN=0x402e90a8, CARD_DIR_NEXT=0x402e9158, CARD_DIR_CLOSE=0x402e91a8,
        STRLEN=0x41489280, SVC_GEOM_BASE=0xa02d26b98,
        PTP_BUF_FN=0x4083af50, PTP_LEN_FN=0x4083af8c, PTP_HDR_FN=0x4083b034,
        PTP_SEND_FN=0x4083b040, PTP_RECV_FN=0x4083b330,
        PTP_STATE_PTR=0xa05690bc4, PTP_RESP_BUF=0xa05691490,
        USB_READY_PTR=0xa031330c4, USB_ADDR_PTR=0xa03134b98, USB_STATE_PTR=0xa03134ba0,
        USB_CHAN_PTR=0xa03134530, USB_BASE_PTR=0xa03132230,
        USB_IPC_START=0xa15c00000, USB_IPC_END=0xa16c10000,
        USB_SEND_FN=0x40ea5a60, USB_ALLOC_FN=0x40ea64b8, USB_FREE_FN=0x40ea6668, USB_SUBMIT_FN=0x40ea67e4,
        USB_HELPER1_FN=0x41482080, USB_HELPER2_FN=0x41482140, USB_HELPER3_FN=0x41481b18, USB_HELPER4_FN=0x41481110,
        OBS_SEG0=0xa02c41f28, OBS_SEG1=0xa058dcf50, OBS_SEG2=0xa03ec625c, OBS_SEG3=0xa02cbb9a8,
        OBS_SEG4=0xa03ec4df8, OBS_SEG5=0xa03ec1528, OBS_SEG6=0xa058db720, OBS_SEG7=0xa058dbbec,
        OBS_MGR_ENTRY=0x4123b930,
        MMU_CTX=0xa05ad53a0, SPIN_TRY=0x40173c60, SPIN_UNLOCK=0x40173d04,
        MMU_CTX_PROTECT=0x401731c0, MMU_CTX_ATTR=0x40173104, MMU_INVAL_ALL=0x4016f1d0,
        RTOS_PUTS=0x40e018a8, RTOS_VSNPRINTF=0x4016a918,
        UI_CUR_PAGE=0x403e9144, UI_POLL=0x403e4554, UI_WAIT=0x403e46d0,
        UI_EV_GROUP=0x403e8d14, UI_EV_SET=0x403e8de0,
        GUI_MUTEX=0xa035b96a8, GUI_LOCK=0x40f40f08, GUI_UNLOCK=0x40f40eb4, CUR_VIEW_PTR=0xa0350dcd8,
        GUI_MARK_DIRTY=0x40401318, GUI_DRAW_BODY=0x40331fa8, GUI_EXT_DRAW_BODY=0x40335ea0,
        GUI_COMPOUND_DRAW=0x4032fe58, GUI_COMPOUND2_DRAW=0x40335524, GUI_ROW_DRAW=0x4032b38c,
        GUI_LIST_COUNT=0x40e7aaa4, GUI_LIST_BEGIN=0x40e7ae54, GUI_LIST_NEXT=0x40e7ac10, GUI_LIST_ADD=0x40e7c614,
        GUI_OBJ_DISABLED=0x40401348, GUI_OBJ_CONTENT=0x40401388, GUI_OBJ_VISIBLE=0x40401368,
        GUI_TEXT_CACHE_REL=0x40338020, GUI_TEXT_ALIGN=0x4040155c, GUI_TEXT_MEASURE=0x4032a74c,
        GUI_BOUNDS_GET=0x4032a628, GUI_OBJ_DISPATCH=0x403327c8, GUI_DIRTY_CANVAS=0x4040672c,
        GUI_GLOBAL_TARGET=0x40400858, GUI_DRAW_REFRESH=0x40404998,
        GUI_BASE_INIT=0x4032a688, GUI_BIND_TARGET=0x4032a6c4, GUI_TARGET_DIMS=0x4032a6f4,
        GUI_GET_VISIBLE=0x40401334, GUI_SET_VISIBLE=0x40401328,
        GUI_OBJ_INSERT=0x404005e4, GUI_OBJ_REMOVE=0x404005ec, GUI_FIND_ROW=0x404005e8,
        GUI_CONST_PAINT_RECT=0x40336334, GUI_GLOBAL_SURF=0x403a4118, GUI_SURF_INIT=0x40335e08,
        GUI_CUR_DEV=0x40401744, GUI_TARGET_EN_GET=0x4034d600, GUI_TARGET_EN_SET=0x4034d5d0,
        GUI_GFX_ACQUIRE=0x4032a1f8, GUI_GFX_RELEASE=0x4032a1fc, GUI_BACKING_RECT=0x4034d990,
        GUI_COMP_SUBMIT=0x403ff968, GUI_COMP_CTX=0x403ff904,
        GUI_RGBA_FLOAT=0x402f38fc, GUI_TRANS_CLEAR=0x40336c10,
        GUI_VIEW_ID=0x4039de70, GUI_VIEW_STATE=0x4039de2c,
        VG_APPEND_PATH=0x4025321c, VG_CLEAR=0x40252e8c, VG_CLEAR_PATH=0x40252fb0,
        VG_CREATE_PAINT=0x40253998, VG_DESTROY_PAINT=0x40253a04, VG_DESTROY_PATH=0x4025301c,
        VG_DRAW_PATH=0x402538fc, VG_GET_ERROR=0x402517fc, VG_GET_PAINT=0x40253b2c,
        VG_GET_FV=0x40251ae8, VG_GET_I=0x40251a84, VG_SET_PAINT=0x40253a74,
        VG_SET_PARAM_FV=0x40251f34, VG_SET_PARAM_I=0x40251db8, VG_SET_FV=0x40251908, VG_SET_I=0x402518a8,
        VG_CREATE_IMG=0x40253d10, VG_DESTROY_IMG=0x40253e40, VG_IMG_SUBDATA=0x40253f74,
        VG_DRAW_IMG=0x4025449c, VG_LOAD_MATRIX=0x40252a68, VG_GET_MATRIX=0x40252ac0,
        VG_GET_PIXELS=0x40254730, VG_SET_PIXELS=0x40254534,
        ED_CB_2B4=0x4052ec5c, ED_CB_2B5=0x4052ec60, ED_CB_2B6=0x4052ec64, ED_CB_2B7=0x4052ec68,
        ED_CB_2BC=0x4052ecb0, ED_CB_2CE=0x4052ec74, ED_CB_2CF=0x4052ec78, ED_CB_2E2=0x4052ecb4,
        ED_CB_334=0x4052ecbc, ED_CB_336=0x4052ecc0, ED_COND=0x403be684,
        ED_TEMPLATE=0xa029278a0, ED_INIT=0x40643910, ED_READ=0x40645a0c, ED_READY=0x40534d00, ED_TRANS=0x403bed38,
        RDR_TITLE_A=0x4033316c, RDR_TITLE_B=0x40330ccc,
        LAY_0=0x403bc678, LAY_1=0x403bc78c, LAY_2=0x403bc8e0, LAY_3=0x403bc6f4,
        LAY_4=0x403bb05c, LAY_5=0x403bb320, LAY_6=0x403bcbd4, LAY_7=0x403bb574,
        DIALOG_DESC=0xa028d30e0, DIALOG_ROWS=0x43d3a27c, PAGE_EVENT_CB2=0x403bec6c,
        EV_2B4=0x2b5, EV_2B5=0x2b6, EV_2B6=0x2b7, EV_2B7=0x2b8, EV_2BC=0x2bd,
        EV_2CE=0x2cf, EV_2CF=0x2d0, EV_2D0=0x2d1, EV_2D1=0x2d2, EV_2DF=0x2e0,
        EV_2E2=0x2e3, EV_334=0x335, EV_336=0x337, EV_END=0x3fe,
        ED_ACCEPT=737, ED_CANCEL=688, ED_BACK=825,
    ),
}


def write_zr_gen_addrs(out, target):
    spec = ZR_ADDR_MAPS[target]
    lines = ['/* Generated by build_c110_menu.py; pure preprocessor literals for C and asm. */']
    str_keys = {k for k in spec if k.endswith('_STR')}
    lines.append('#ifndef __ASSEMBLER__')
    for k in sorted(str_keys):
        lines.append(f'#define FX_ZR_{k} {json.dumps(spec[k])}')
    lines.append('#endif')
    for k, v in spec.items():
        if k in str_keys:
            continue
        lines.append(f'#define FX_ZR_{k} {v:#x}' if v >= 0x100 else f'#define FX_ZR_{k} {v}')
    (out / 'zr_gen_addrs.h').write_text('\n'.join(lines) + '\n', encoding='ascii')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware',type=Path,required=True,help='pinned original ZR C1.10 or C2.00 application component')
    parser.add_argument('--target',choices=tuple(ZR_TARGET_HOOKS),default=None,help='explicit ZR target (auto-detected by SHA-256 if omitted)')
    parser.add_argument('--output-dir',default='build/native-menu-build',
        help='isolated build directory (in-tree or out-of-tree)')
    parser.add_argument('--overwrite',action='store_true',help='replace an existing --output-dir')
    parser.add_argument('--timeout',type=int,default=60,help='per-invocation compiler/linker timeout in seconds (default: 60)')
    parser.add_argument('--demo-frames',type=int,default=450,help='bounded test duration; full demo acceptance requires450')
    parser.add_argument('--native-capture',action='store_true',
        help='link native C1.10 capture bindings; release still requires exact-image evidence')
    parser.add_argument('--sensor-trace',action='store_true',
        help='link bounded passive native sensor submit/return tracing; no active sensor commands')
    parser.add_argument('--event-trace',action='store_true',help='fixed consumed-input/native event templates; implies --sensor-trace')
    parser.add_argument('--card-port-inputs',action='store_true',help='compile native inputs for a card Port')
    parser.set_defaults(qemu_test=False,capture_experiment=False,native_file_test_backend=False,fault_case=None,fault_module_dir='',fault_on_shooting=False)
    args=parser.parse_args()
    if args.event_trace:args.sensor_trace=True
    if args.native_capture and (args.capture_experiment or args.qemu_test):
        parser.error('native capture and isolated experiment builds are distinct')
    capture=args.capture_experiment or args.native_capture
    if args.capture_experiment and not args.qemu_test:
        parser.error('unqualified capture binding requires --qemu-test')
    if (args.native_file_test_backend or args.fault_case) and not args.qemu_test:
        parser.error('test storage/fault injection requires --qemu-test')
    if args.fault_on_shooting and not args.fault_case:parser.error('shooting fault requires an explicit fault component')
    if not 1<=args.demo_frames<=450:parser.error('demo frames must be1..450')
    if args.timeout<1:parser.error('--timeout must be a positive integer')
    from platform_profiles import PROFILES,load,generate,firmware_tag
    firmware=args.firmware
    fw_sha=hashlib.sha256(firmware.read_bytes()).hexdigest()
    target=args.target
    if target is None:
        matched=[t for t in ZR_TARGET_HOOKS if PROFILES[t]['sha256']==fw_sha]
        if len(matched)!=1:raise ValueError('firmware SHA-256 does not match a supported ZR target')
        target=matched[0]
    if target!='zr-c110' and (capture or args.sensor_trace or args.event_trace or args.fault_case or args.native_file_test_backend):
        parser.error('capture/trace/fault/test-backend flags are only defined for zr-c110')
    if target=='zr-c110':
        from target_c110 import load_profile
        load_profile()
    profile,official=load(target,firmware)
    target_hooks,target_preimages=ZR_TARGET_HOOKS[target]
    original=official
    source_kind='official-c110-eg'
    source_sha=hashlib.sha256(original).hexdigest()
    if source_kind=='analysis-capture' and source_sha!=SOURCE_SHA:raise ValueError('C1.10 analysis image pin differs')
    from inspect_c110_display_abi import inspect
    display_abi=inspect(original,target)
    from inspect_c110_file_abi import inspect as inspect_files
    file_abi=inspect_files(original,target)
    raw_out=Path(args.output_dir)
    out=prepare_output_dir(raw_out if raw_out.is_absolute() else ROOT/raw_out,root=ROOT,overwrite=args.overwrite,create=True)
    write_zr_gen_addrs(out,target)
    def canon(p):
        p=Path(p).resolve()
        return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else 'generated/'+p.relative_to(out).as_posix()
    platform=generate(target,firmware,out/'bindings')
    from displaced import prepare
    displaced_inputs=prepare(target,original,out)
    from native_ui_dispatch_sites import call as ui_call,sites as ui_sites,verify_original as verify_ui
    verify_ui(target,official)
    from native_font_sites import sites as font_sites,verify_original as verify_font
    verify_font(target,official)
    temporary=out/'compiler-temp'
    temporary.mkdir(exist_ok=True)
    for name in ('TEMP','TMP','TMPDIR'):os.environ[name]=str(temporary)
    if target=='zr-c110':
        from target_c110 import PACKAGE_SHA256,require_module_target
    else:
        PACKAGE_SHA256=profile['module_identity']
        def require_module_target(pkg):
            from module_header import entry_abi
            entry_abi(pkg)
            if pkg[24:56]!=bytes.fromhex(PACKAGE_SHA256):
                raise ValueError('module header must target the pinned '+target+' identity')
    package_path=(Path(args.fault_module_dir)/args.fault_case/'faulty.wlm') if args.fault_case else None
    if package_path and not package_path.is_absolute():package_path=ROOT/package_path
    package=package_path.read_bytes() if package_path else b''
    fault_case=None
    if args.fault_case:
        if args.output_dir=='build/native-menu-build':
            raise ValueError('fault tests require a separate --output-dir')
        fault_case=json.loads((package_path.parent/'module-case.json').read_text())
        if (fault_case['fault_case']!=args.fault_case or fault_case['target_version']!='C 1.10' or
            fault_case['module_sha256']!=hashlib.sha256(package).hexdigest() or
            any(hashlib.sha256((ROOT/p).read_bytes()).hexdigest()!=h for p,h in fault_case['source_sha256'].items())):
            raise ValueError('fault component source/package identity differs')
    if package:require_module_target(package)
    if package and not 128<len(package)<=16384:
        raise ValueError('bounded demo card module required')
    digest=hashlib.sha256(package).digest() if package else bytes(32)
    def array(value):return ','.join(str(v) for v in value)
    boot_drive = profile.get('boot_drive', 'A') if 'profile' in locals() else 'A'
    (out/'c110_demo_config.h').write_text(
        '#define FX_C110_MODULE_PATH "'+('FENESTRA/faulty.wlm' if fault_case else 'Fenestra core')+'"\n'+
        f'#define FX_C110_NATIVE_MODULE_PATH "{boot_drive}:\\\\FENESTRA\\\\'+('faulty.wlm' if fault_case else 'demo.wlm')+'"\n'+
        '#define FX_C110_DEMO_PACKAGE_SIZE '+str(len(package))+'u\n'+
        '#define FX_C110_DEMO_FRAME_LIMIT '+str(args.demo_frames)+'u\n'+
        'static const unsigned char fx_c110_demo_package_sha[32]={'+array(digest)+'};\n'+
        'static const unsigned char fx_c110_demo_firmware_sha[32]={'+array(bytes.fromhex(PACKAGE_SHA256))+'};\n')
    clang,linker,objcopy,nm=(shutil.which(n) for n in ("clang","ld.lld","llvm-objcopy","llvm-nm"))
    if not all((clang,linker,objcopy,nm)):
        raise RuntimeError("LLVM compiler/linker/binutils required")
    sources=["src/module_bus.c","src/native_resources.c","src/worker_wait.c","src/capacity.c","src/slot_pool.c","src/machine.c","src/hooks.c","src/native_hook_pages.c","src/module_manager.c","src/native_modules.c","src/services.c","src/platform.c","src/binding_store.c","src/native_call.c","src/native_call_a64.S","src/platform_native.c","src/native_editor.c","src/native_menu.c","src/native_ui.c","src/native_ui_routes.c","src/native_ui_pager.c","src/native_ui_editor.c","src/ui_document.c","src/native_ui_reader.c","src/text_page.c","src/native_text.c","src/native_font.c","src/text_regions.c","src/native_apps.c","src/text_fit.c","src/native_visibility.c","src/native_title.c","src/native_ui_callbacks.c","src/platform/zr_c110/services.c","src/startup.c","src/platform/zr_c110/startup.c",
             "src/startup_files.c","src/platform/zr_c110/startup_files.c","src/platform/zr_c110/startup_trampoline.S","src/platform/zr_c110/menu.c","src/settings.c","src/debug.c","src/runtime.c",
             "src/ptp.c","src/ptp_device_info.c","src/native_ptp.c","src/platform/zr_c110/ptp.c","src/platform/zr_c110/ptp_device_info.c","src/platform/zr_c110/ptp_trampoline.S",
             "src/native_linux.c", "src/transfers.c", "src/platform/zr_c110/usb_debug.c",
             "src/platform/zr_c110/rtos_debug.c","src/native_rtos.c","src/native_rtos_monitor.c",
             "src/observation.c","src/platform/zr_c110/observation.c",
             "src/platform/zr_c110/rtos_shell.c","src/platform/zr_c110/rtos_printf.S",
             "src/platform/zr_c110/demo_worker.c","src/platform/zr_c110/private_call.S",
             "src/platform/zr_c110/user_call.S",
             "src/platform/zr_c110/display.c","src/scene.c","src/platform/zr_c110/scene.c",
             "src/native_display.c","src/native_scene.c","src/native_vg_call.S","src/platform/zr_c110/display_profile.c",
             "src/platform/zr_c110/vg_call.S",
             "src/module_load_buffer.c","src/accounting.c","src/file_card.c",
             "src/loader.c","src/exec.c","src/module.c","src/memory.c","src/sha256.c","src/card.c",
             "src/text.c","src/platform/zr_c110/text.c"]
    sources+=['src/nor.c','src/native_nor.c','src/overlay_ranges.c','src/nor_redirect.c','src/native_nor_redirect.c','src/nor_cpu.c','src/native_nor_cpu.c','src/native_mmu_engine.c',
              'src/extensions.c','src/extensions_native.c','src/resident.c','src/resident_native.c','src/stream.c']
    if fault_case:sources.append('modules/card_test/menu.c')
    hooks=dict(target_hooks)
    ui_hooks=ui_sites(target);font_hooks=font_sites(target);hooks.update(ui_hooks);hooks.update(font_hooks)
    sources+=['src/ui_dispatch.c','src/native_ui_dispatch.c','src/platform/zr_c110/ui_dispatch_profile.c','src/tasks.c','src/native_tasks.c']
    generated_headers=[canon(out/'bindings/platform_bindings.h'),
                       canon(out/'bindings/platform_port_profile.h'),
                       canon(out/'zr_gen_addrs.h')];host_inputs=['host/build_c110_menu.py','host/inspect_c110_display_abi.py','host/inspect_c110_file_abi.py','host/inspect_nor_layout.py','host/inspect_nor_access.py','host/inspect_nor_resource.py','host/inspect_nor_cpu.py','host/target_c110.py','targets/nikon-zr.json','host/compiler_dependencies.py','host/platform_profiles.py','host/native_binding_inventory.py','emulation/c110_menu.ld','emulation/native_ui_dispatch_sites.py','emulation/native_font_sites.py']
    from c110_menu_image import SENSOR_TRACE_HOOKS,SENSOR_TRACE_PREIMAGES,direct_branch
    if args.sensor_trace:
        sources += ['src/platform/zr_c110/sensor_trace.c','src/platform/zr_c110/sensor_trace_native.c',
                    'src/platform/zr_c110/sensor_trace_gate.S']
        hooks.update(SENSOR_TRACE_HOOKS)
        for address,before in SENSOR_TRACE_PREIMAGES.items():
            if original[address-BASE:address-BASE+4]!=before:raise ValueError('sensor trace preimage differs')
    event_hooks={};event_link=[]
    if args.event_trace:
        from c110_event_sites import HOOKS as event_hooks,emit as emit_events,link_args as event_link_args
        assembly,header=emit_events(official,pie=args.card_port_inputs)
        event_link=event_link_args(assembly)
        generated=out/'event_gates.S';generated.write_text(assembly)
        config=out/'c110_event_config.h';config.write_text(header);generated_headers.append(canon(config))
        sources += ['src/platform/zr_c110/event_trace.c','src/platform/zr_c110/event_trace_native.c',
                    'src/platform/zr_c110/frame_debug.c',canon(generated)]
        host_inputs.append('host/c110_event_sites.py');hooks.update(event_hooks)
    if capture:
        from c110_capture_trampolines import HOOKS as CAPTURE_HOOKS, RUNTIME_HOOKS, emit
        generated=out/'capture_trampolines.S'
        generated.write_text(emit(official,runtime=True))
        sources += ['src/capture_profile.c','src/records.c','src/video_configuration.c','src/platform/zr_c110/capture_projection.c',
                    'src/platform/zr_c110/capture_hooks.c','src/platform/zr_c110/capture_menu.c',
                    'src/platform/zr_c110/capture_quick.c',
                    canon(generated)]
        hooks.update({address:'fx_c110_capture_'+name for name,(address,_) in
                      {**CAPTURE_HOOKS,**RUNTIME_HOOKS}.items()})
        for address,expected in {**CAPTURE_HOOKS,**RUNTIME_HOOKS}.values():
            if hashlib.sha256(original[address-BASE:address-BASE+16]).hexdigest()!=expected:
                raise ValueError('capture entry differs in native analysis image')
    if args.native_file_test_backend:
        sources += ['emulation/pcie_nvme.c','emulation/c110_file_card.c','src/exfat.c']
    local_headers=[p.relative_to(ROOT).as_posix() for p in (ROOT/'src/platform/zr_c110').glob('*.h')]
    identity_inputs=sorted(set([canon(p) for p in displaced_inputs]+['host/displaced.py']+sources+local_headers+generated_headers+host_inputs+['host/build_c110_menu.py']+
        [p.relative_to(ROOT).as_posix() for p in (ROOT/'include').glob('*.h')]))
    debug_configuration={}
    def write_debug_identity(inputs):
        nonlocal debug_configuration
        debug_identity,debug_configuration=identity_configuration(ROOT,out,inputs,{
            'module_sha256':digest.hex(),'input_sha256':source_sha,
            'compiler':subprocess.check_output([clang,'--version'],text=True).strip(),
            'configuration':{'capture':bool(capture),'native_capture':args.native_capture,
                'qemu_test':args.qemu_test,'native_file_test_backend':args.native_file_test_backend,
                'fault_case':args.fault_case,'fault_on_shooting':args.fault_on_shooting,
                'demo_frames':args.demo_frames,'sensor_trace':args.sensor_trace,'event_trace':args.event_trace},
            'kind':'source-and-build-configuration/v2'})
        (out/'c110_debug_identity.h').write_text(
            'static const unsigned char fx_c110_debug_identity[32]={'+array(debug_identity)+'};\n'+
            'static const unsigned char fx_c110_debug_base[32]={'+array(bytes.fromhex(profile['sha256']))+'};\n'+
            'static const unsigned char fx_c110_debug_package[32]={'+array(bytes.fromhex(PACKAGE_SHA256))+'};\n')
        return debug_identity
    debug_identity=write_debug_identity(identity_inputs)
    commands=[];objects=[];dependency_graph={};compilations={}
    identity_header=canon(out/'c110_debug_identity.h')
    def run(command):
        subprocess.run(command,cwd=ROOT,check=True,timeout=args.timeout)
        commands.append(command)
    for source in sources:
        obj=out / (source.replace('/','_').replace('.','_')+".o")
        src_arg=str(out/source[len('generated/'):]) if source.startswith('generated/') else source
        flags=[clang,"--target=aarch64-none-elf","-std=c11",native_optimization(source),"-Wall","-Wextra","-Werror",
             "-Wconversion","-Wshadow","-ffreestanding","-fno-builtin","-mgeneral-regs-only",
             "-mstrict-align","-fno-stack-protector","-fno-unwind-tables",
             "-fno-asynchronous-unwind-tables","-ffunction-sections","-fdata-sections",
             "-DFX_FREESTANDING=1","-DFX_PLATFORM_PROFILE=1","-DFX_ZR_TARGET_GEN_HEADER=1","-DFX_NATIVE_SCENE=1","-DFX_NATIVE_TASKS=1","-DFX_NATIVE_UI_INPUT=1","-I","include","-I",str(out),"-I",str(out/'bindings')]
        if args.card_port_inputs:flags += ['-fpie','-fvisibility=hidden','-DFX_CARD_NOR_REDIRECT=1','-DFX_CARD_PORT_INPUTS=1']
        if args.native_file_test_backend:flags += ['-DFX_NATIVE_FILE_TEST_BACKEND=1','-I','emulation']
        if args.qemu_test:flags += ['-DFX_C110_QEMU_TEST=1']
        if capture:flags += ['-DFX_C110_CAPTURE_EXPERIMENT=1']
        if args.sensor_trace:flags += ['-DFX_C110_SENSOR_TRACE=1']
        if args.event_trace:flags += ['-DFX_C110_EVENT_TRACE=1']
        if fault_case:flags += ['-DFX_C110_FAULT_TEST=1']
        if args.fault_on_shooting:flags += ['-DFX_C110_FAULT_ON_SHOOTING=1']
        if source.endswith('.S'):flags=[clang,"--target=aarch64-none-elf","-DFX_ZR_TARGET_GEN_HEADER=1","-I","include","-I",str(out)]
        dep=obj.with_suffix('.d')
        command=[*flags,'-MMD','-MF',str(dep),'-MT','fx_core',"-c",src_arg,"-o",str(obj)]
        run(command);compilations[src_arg]=command
        dependency_graph[src_arg]=dependencies(dep,ROOT,out)
        objects.append(str(obj))
    # Generated identity cannot hash itself. Discover actual transitive includes
    # through the compiler, then rebuild only units that consume that identity.
    debug_identity,complete_identity_inputs,identity_rebuilt=finalize_identity(
        identity_inputs,dependency_graph,identity_header,debug_identity,write_debug_identity,
        lambda source:run(compilations[source]))
    compiled_inputs=sorted({name for group in dependency_graph.values() for name in group})
    elf=out / "menu.elf"
    obj_rsp=out / "objects.rsp"
    obj_rsp.write_text("\n".join('"' + Path(o).as_posix() + '"' for o in objects) + "\n", encoding="utf-8")
    run([linker,"-m","aarch64elf",
         *(['--defsym=__fx_code_limit=0x405a0000'] if args.card_port_inputs else []),
         "-T","emulation/c110_menu.ld","--gc-sections",
         "--undefined=fx_c110_menu_page",
         "--undefined=fx_c110_rtos_printf","--undefined=fx_native_rtos_metadata",
         "--undefined=fx_c110_menu_layout","--undefined=fx_c110_system_dispatch",
         "--undefined=fx_c110_startup_metadata","--undefined=fx_c110_ptp_owner_metadata",
         "--undefined=fx_c110_ptp_lookup","--undefined=fx_c110_ptp_session",
         "--undefined=fx_c110_ptp_metadata",
         "--undefined=fx_c110_observation_metadata",
         "--undefined=fx_c110_demo_metadata",
         "--undefined=fx_c110_debug_metadata",
         "--undefined=fx_c110_demo_display_metadata",
         "--undefined=fx_c110_demo_text_metadata",
         "--undefined=fx_c110_storage_metadata",
         "--undefined=fx_c110_isolation_metadata",
         "--undefined=fx_c110_preemption_metadata","--undefined=fx_c110_simd_metadata","--undefined=fx_c110_services_metadata",
         "--undefined=fx_c110_scene_metadata",
         "--undefined=fx_c110_shooting_metadata",
         *(['--undefined=fx_c110_sensor_trace_metadata','--undefined=fx_c110_sensor_trace_owner_metadata',
             '--undefined=fx_c110_sensor_trace_pre','--undefined=fx_c110_sensor_trace_post',
             '--defsym=fx_c110_sensor_trace_native_spi=0x40eafab4',
             '--defsym=fx_c110_sensor_trace_native_return=0x413522ac',
             '--defsym=fx_c110_sensor_trace_native_after_cmp=0x413522b0'] if args.sensor_trace else []),
         *event_link,*(['--undefined=fx_c110_event_trace_metadata','--undefined=fx_c110_event_trace_owner_metadata',
            '--undefined=fx_c110_frame_sample_metadata',
            *['--undefined='+n for n in event_hooks.values()]] if args.event_trace else []),
         *['--undefined='+name for name in sorted(set(hooks.values()))],
         *(['--undefined=fx_c110_capture_menu_metadata'] if capture else []),
         *(['--undefined=fx_c110_file_test_metadata'] if args.native_file_test_backend else []),
         *(['--undefined=fx_c110_card_port_attach',
            '--defsym=fx_card_nor_cpu_profile=0',
            '--defsym=fx_core_image_bounds=0',
            '--defsym=fx_card_port_wait_boot=0',
            '--defsym=fx_card_port_notify_shutdown=0',
            '--defsym=fx_card_port_cancel_shutdown=0',
            '--defsym=fx_card_port_boot_aborted=0',
            '--defsym=fx_card_port_card_mounted=0',
            '--defsym=fx_card_port_state_get=0',
            '--defsym=fx_card_port_state_publish=0',
            '--defsym=fx_card_port_nvm_on_latch=0',
            '--defsym=fx_card_port_nvm_poll=0',
            '--defsym=fx_card_port_nvm_clear=0',
            '--defsym=fx_card_port_nvm_status=0'] if args.card_port_inputs else []),
         "--undefined=fx_c110_menu_text","--undefined=fx_c110_menu_metadata",
         '--undefined=fx_native_modules_metadata','--undefined=fx_c110_menu_ui_metadata','--undefined=fx_c110_manager_ui_metadata',
         '--undefined=fx_native_load_buffer_metadata','--undefined=fx_native_load_owner_metadata','--undefined=fx_worker_wait_metadata','--undefined=fx_native_font_index_metadata','--undefined=fx_native_ui_dispatch_metadata','--undefined=fx_native_ui_topology_metadata','--undefined=fx_native_ui_editor_metadata','--undefined=fx_native_ui_reader_metadata','--undefined=fx_ui_controls_metadata','--undefined=fx_native_ui_pager_metadata',f"@{obj_rsp}","-o",str(elf)])
    link=commands[-1]
    binary=out / "menu.bin"
    run([objcopy,"-O","binary","--only-section=.text","--only-section=.rodata",str(elf),str(binary)])
    symbols={}
    for line in subprocess.check_output([nm,"--defined-only",str(elf)],text=True).splitlines():
        values=line.split()
        if len(values)==3:symbols[values[2]]=int(values[0],16)
    extension=binary.read_bytes()
    for address,(trampoline,expected_hex) in target_preimages.items():
        expected=original[address-BASE:address-BASE+16]
        if hashlib.sha256(expected).hexdigest()!=expected_hex:raise ValueError('displaced instructions hash differs')
        offset=symbols[trampoline]-CODE
        if original[address-BASE:address-BASE+16]!=expected or extension[offset:offset+16]!=expected:
            raise ValueError('ZR PTP displaced instructions differ')
    if args.card_port_inputs:
        from card_port_inputs import write
        write(out,target,original,compilations,link,hooks,ui_hooks.keys() | font_hooks.keys())
        return
    # The existing pinned padding capacity is independent of trace features.
    # Larger generic SDK builds must not force unrelated debugger hooks on.
    reserved=0x60000 if args.sensor_trace or len(extension)>0x20000 else 0x20000
    if not extension or len(extension)>reserved:
        raise ValueError("bounded native menu experiment required")
    patched=bytearray(original)
    if any(original[CODE-BASE:CODE-BASE+reserved]):
        raise ValueError('pinned emulator ROM reservation is not empty')
    patched[CODE-BASE:CODE-BASE+len(extension)]=extension
    changes=[]
    changes.append({'address':hex(CODE),'symbol':'emulator_reserved_menu_rom',
                    'before':original[CODE-BASE:CODE-BASE+len(extension)].hex(),'after':extension.hex()})
    for address,name in hooks.items():
        offset=address-BASE
        narrow=address in SENSOR_TRACE_HOOKS or address in event_hooks or address in ui_hooks or address in font_hooks
        width=4 if narrow else 16
        before=bytes(patched[offset:offset+width])
        after=ui_call(address,symbols[name]) if address in ui_hooks or address in font_hooks else direct_branch(address,symbols[name]) if narrow else struct.pack("<IIQ",0x58000050,0xd61f0200,symbols[name])
        patched[offset:offset+width]=after
        changes.append({"address":hex(address),"symbol":name,"before":before.hex(),"after":after.hex()})
    restored=bytearray(patched[:len(original)])
    for change in changes:
        at=int(change["address"],16)-BASE
        restored[at:at+len(bytes.fromhex(change['before']))]=bytes.fromhex(change["before"])
    if restored!=original:
        raise ValueError("menu/PTP patch changed other original bytes")
    path=out / "c110-menu.snapshot"
    path.write_bytes(patched)
    manifest={"target":target,"target_version":profile['version'],"scope":"compiled "+target+" core; independent validation required",
              "source_kind":source_kind,"application_image_from_runtime_capture":source_kind=="analysis-capture",
              "compile_input":{"path":str(firmware.resolve()),
                               "sha256":source_sha,"bytes":len(original)},
              "flashable":False,"physical_camera_accessed":False,"base_sha256":source_sha,
              "original_bytes":len(original),"sha256":hashlib.sha256(patched).hexdigest(),
              "file":path.name,"code_address":hex(CODE),"code_bytes":len(extension),
              "changes":changes,"symbols":{k:hex(v) for k,v in symbols.items()},
              "source_sha256":{p:hashlib.sha256(resolve_source_path(p,ROOT,out).read_bytes()).hexdigest() for p in sources+[
                  'include/fenestra_c110_demo.h','include/fenestra_c110_display.h',
                  'include/fenestra_interrupt.h','include/fenestra_fault_test.h','include/fenestra_file_card.h',
                  'include/fenestra_startup.h','include/fenestra_c110_startup.h','include/fenestra_c110_usb.h',
                  'include/fenestra_c110_rtos.h',
                  'include/fenestra_text.h','include/fenestra_plugin_menu.h','include/fenestra_ptp.h']+
                  [p.relative_to(ROOT).as_posix() for p in sorted((ROOT/'include').glob('*.h'))]+local_headers+generated_headers+host_inputs+compiled_inputs+complete_identity_inputs},
              "compiler_dependencies":dependency_graph,
              "commands":commands,"original_boot_instructions_unchanged":patched[:0x1a58]==original[:0x1a58],
              "original_bytes_preserved_except_menu_interfaces":False,
              "original_bytes_preserved_except_declared_hooks":True,
              "ptp_hook_version":2,"startup_hook_version":1,"rtos_hook_version":1,"navigation_hook_version":1,
              "native_namespace":platform['native_namespace'],
              "native_binding_inventory_version":2,
              "module_discovery_version":1 if fault_case else 2,"module_selection":"native directory .wlm / .wlm.disabled; entry ABI from header; no catalog file",
              "module_entry_abi":0 if fault_case else 1,"core_module_pin":bool(fault_case),
              "observation_service_version":1,"debug_build_identity":debug_identity.hex(),
              "sensor_trace_hook_version":1 if args.sensor_trace else 0,
              "event_trace_hook_version":1 if args.event_trace else 0,
              "ui_dispatch_hook_version":1,"font_scope_hook_version":2,
              "debug_build_identity_kind":"source-and-build-configuration/v2",
              "debug_identity_scheme":2,"debug_identity_configuration":debug_configuration,
              "debug_identity_header":identity_header,"debug_identity_rebuilt":identity_rebuilt,
              "capture_hook_version":3 if capture else 0,
              "card_module_file":"faulty.wlm" if fault_case else None,
              "card_module_source":(package_path.resolve().relative_to(ROOT).as_posix() if package_path.resolve().is_relative_to(ROOT) else str(package_path.resolve())) if package_path else None,
              "card_module_sha256":hashlib.sha256(package).hexdigest() if package else None,
              "emulator_rom_reservation":{"start":hex(CODE),"bytes":reserved,
                  "original_content":"all zero component alignment padding","physical_firmware_allocation_qualified":False},
              "qualification":{"native_entry":False,"activate":False,"card_module":False,"demo":False}}
    metadata_offset=symbols['fx_c110_menu_metadata']-CODE
    manifest['menu_metadata']=list(struct.unpack_from('<8I',extension,metadata_offset))
    manifest['module_manager_layout']=list(struct.unpack_from('<22I',extension,symbols['fx_native_modules_metadata']-CODE))
    manifest['native_ui_layout']=list(struct.unpack_from('<9I',extension,symbols['fx_c110_menu_ui_metadata']-CODE))
    manifest['native_manager_ui_layout']=list(struct.unpack_from('<5I',extension,symbols['fx_c110_manager_ui_metadata']-CODE))
    manifest['module_load_buffer_layout']=list(struct.unpack_from('<15I',extension,symbols['fx_native_load_buffer_metadata']-CODE))
    manifest['module_load_owner_layout']=list(struct.unpack_from('<3I',extension,symbols['fx_native_load_owner_metadata']-CODE))
    manifest['worker_wait_layout']=list(struct.unpack_from('<14I',extension,symbols['fx_worker_wait_metadata']-CODE))
    manifest['native_font_index_layout']=list(struct.unpack_from('<14I',extension,symbols['fx_native_font_index_metadata']-CODE))
    manifest['native_ui_dispatch_layout']=list(struct.unpack_from('<10I',extension,symbols['fx_native_ui_dispatch_metadata']-CODE))
    manifest['native_ui_topology_layout']=list(struct.unpack_from('<10I',extension,symbols['fx_native_ui_topology_metadata']-CODE))
    manifest['ui_controls_layout']=list(struct.unpack_from('<15I',extension,symbols['fx_ui_controls_metadata']-CODE))
    manifest['native_ui_pager_layout']=list(struct.unpack_from('<19I',extension,symbols['fx_native_ui_pager_metadata']-CODE))
    if capture:
        manifest['capture_menu_metadata']=list(struct.unpack_from('<11I',extension,symbols['fx_c110_capture_menu_metadata']-CODE))
        manifest['capture_qualification']={'native_menu_selection':False,'live_recording':False,
            'physical_camera':False,'release_allowed':False}
    manifest['ptp_metadata']=list(struct.unpack_from('<8I',extension,symbols['fx_c110_ptp_metadata']-CODE))
    manifest['ptp_capabilities']={'transport':'original C1.10 vendor PTP',
        'implemented':['hello','asynchronous status','binary echo','retained-result fetch',
            'out-of-band job status/cancel/release (0x95e3)',
            'worker diagnostics','module region inventory','bounded module region read',
            'normal Linux IPC bridge','retained Linux agent requests','native RTOS register/translation/RAM monitor'],
        'linux_agent_handshake_required':True,
        'linux_agent_qualification':'separate syscall/shared-loop reports required; physical IPC unverified',
        'linux_shell':'external agent after verified runtime handshake',
        'rtos_shell':True,'native_call':True,
        'memory_read_write':'RTOS direct native addresses without region admission; Linux process_vm via agent',
        'physical_usb_verified':False,'device_info_advertisement':False,
        'local_enable_required':True,'disconnect_hook_runtime_verified':False}
    manifest['demo_metadata']=list(struct.unpack_from('<7I',extension,symbols['fx_c110_demo_metadata']-CODE))
    manifest['debug_metadata']=list(struct.unpack_from('<10I',extension,symbols['fx_c110_debug_metadata']-CODE))
    manifest['display_metadata']=list(struct.unpack_from('<7I',extension,symbols['fx_c110_demo_display_metadata']-CODE))
    manifest['scene_metadata']=list(struct.unpack_from('<18I',extension,symbols['fx_c110_scene_metadata']-CODE))
    manifest['demo_frame_limit']=args.demo_frames
    manifest['isolation_metadata']=list(struct.unpack_from('<10I',extension,symbols['fx_c110_isolation_metadata']-CODE))
    shooting_version=struct.unpack_from('<I',extension,symbols['fx_c110_shooting_metadata']-CODE+4)[0]
    manifest['shooting_metadata']=list(struct.unpack_from('<5I' if shooting_version==3 else '<4I',extension,symbols['fx_c110_shooting_metadata']-CODE))
    manifest['fault_on_shooting']=args.fault_on_shooting
    manifest['module_execution']={'exception_level':0,'kernel_state_accessible':False,
        'exchange':'read-only services; copied and validated scenes','preemption_verified':False}
    manifest['qemu_test_only']=args.qemu_test
    manifest['capture_runtime_build']='native-c110-v1' if args.native_capture else 'experiment' if capture else None
    manifest['observation_metadata']=list(struct.unpack_from('<17I',extension,symbols['fx_c110_observation_metadata']-CODE))
    if args.sensor_trace:
        manifest['sensor_trace_metadata']=list(struct.unpack_from('<11I',extension,symbols['fx_c110_sensor_trace_metadata']-CODE))
        manifest['sensor_trace_owner_metadata']=list(struct.unpack_from('<4I',extension,symbols['fx_c110_sensor_trace_owner_metadata']-CODE))
    if args.event_trace:
        manifest['event_trace_metadata']=list(struct.unpack_from('<11I',extension,symbols['fx_c110_event_trace_metadata']-CODE))
        manifest['event_trace_owner_metadata']=list(struct.unpack_from('<4I',extension,symbols['fx_c110_event_trace_owner_metadata']-CODE))
        manifest['frame_sample_metadata']=list(struct.unpack_from('<16I',extension,symbols['fx_c110_frame_sample_metadata']-CODE))
        manifest['native_frame_lease_version']=0
        manifest['native_frame_first_fault_version']=0
        manifest['native_consumer_handoff_version']=0
        manifest['native_lifecycle_journal_version']=0
        manifest['unchecked_debug_version']=1
    manifest['physical_activation_blocked']=False
    manifest['activation_policy']='local Activate or card-configured auto activation after native readiness; verified flag before activation; no Deactivate'
    manifest['internal_flash_write_policy']='core has no automatic Flash writer; EL0 MMIO unmapped; explicit privileged debug writes/calls are unrestricted'
    manifest['physical_runtime_verified']=False
    manifest['storage_backend']='C1.10 native file open/read/close; bounded snapshot before Loader validation'
    if fault_case:manifest['fault_test']=fault_case
    manifest['display_backend']='Nikon C1.10 native GUI object/list/paint service; no direct display MMIO'
    manifest['demo_surface']='original foreground composition plane; background menu chrome preserved'
    manifest['display_abi']=display_abi
    manifest['file_abi']=file_abi
    manifest['text_metadata']=list(struct.unpack_from('<5I',extension,symbols['fx_c110_demo_text_metadata']-CODE))
    manifest['storage_metadata']=list(struct.unpack_from('<5I',extension,symbols['fx_c110_storage_metadata']-CODE))
    manifest['card_not_ready_policy']='no panic before descriptor acquisition; explicit local retry; no automatic mount or controller access'
    manifest['menu_row_count']=6 if fault_case else 5
    manifest['ptp_owner_metadata']=list(struct.unpack_from('<4I',extension,symbols['fx_c110_ptp_owner_metadata']-CODE))
    manifest['startup_metadata']=list(struct.unpack_from('<8I',extension,symbols['fx_c110_startup_metadata']-CODE))
    tag=firmware_tag(profile['sha256'])
    manifest['startup_policy']={'default_auto':False,'flag':f'A:\\FENESTRA\\B_{tag}.FLG','config_slots':[f'S_{tag}.0',f'S_{tag}.1'],'abnormal_blocks_activation':False,'abnormal_suppresses_next_auto_only':True,'auto_activate_clears_abnormal':True,'normal_shutdown_requires_quiesced':True,
        'attach_after_original_event':20,'early_ready_or_mount_cannot_initialize':False,'menu_lookup_cannot_initialize':True}
    manifest['module_simd_layout']=list(struct.unpack_from('<7I',extension,symbols['fx_c110_simd_metadata']-CODE))
    manifest['preemption_metadata']=list(struct.unpack_from('<5I',extension,symbols['fx_c110_preemption_metadata']-CODE))
    manifest['services_metadata']=list(struct.unpack_from('<12I',extension,symbols['fx_c110_services_metadata']-CODE))
    manifest['module_services']={'abi':1,'catalog':None,'discovery':'FENESTRA/*.wlm','additional_modules':4,'video_capture_transaction':bool(args.native_capture)}
    manifest['menu_layout']=list(struct.unpack_from('<12I',extension,symbols['fx_c110_menu_layout']-CODE))
    manifest['menu_organization']={'revision':3,'setup_entries':['Fenestra','WonderLantern'],
        'fenestra':['Enable','Modules','USB Debug (Off/On)',*(['Failsafe test'] if fault_case else []),'Reset settings','Back'],
        'wonderlantern':['demo','Module demo','Write text','Back'] if fault_case else ['module contributions','Back'],
        'plugin_contributions':['modules/card_test/menu.c'] if fault_case else [],
        'card_test_scope':'historical trusted fixture' if fault_case else 'independent service-ABI module',
        'dynamic_plugin_menu_registration':True}
    manifest['demo_before_fault']=bool(fault_case and args.fault_case=='software-panic' and not args.fault_on_shooting)
    manifest['fault_action_stage']=(26 if manifest['demo_before_fault'] else 24) if fault_case else None
    manifest['software_interrupt']={'svc_immediate':'0x464e','scope':'isolated EL0 module software fault trap',
        'native_vbar_restored':True,'hardware_irq_or_preemption':False}
    manifest['text_write']={'path':'A:\\FENESTRA\\fenestra.txt','replace_existing':False,
        'backend':'C1.10 native filesystem wrappers','success_requires':'close and exact readback'}
    manifest['native_file_test_backend']=args.native_file_test_backend
    if args.native_file_test_backend:
        manifest['file_test_metadata']=list(struct.unpack_from('<5I',extension,symbols['fx_c110_file_test_metadata']-CODE))
        manifest['source_sha256']['src/nvme.c']=hashlib.sha256((ROOT/'src/nvme.c').read_bytes()).hexdigest()
        manifest['file_test_backend_scope']='isolated NVMe partition device callbacks; Nikon registers/mounts/creates/writes filesystem normally; not physical HAL'
    if source_kind=='official-c110-eg':
        windows=[]
        for kind in ('display_abi','file_abi'):
            for name,window in manifest[kind]['functions'].items():
                windows.append(dict(name=kind+'/'+name,address=window['address'],bytes=window['bytes'],sha256=window['sha256']))
        from native_binding_inventory import addresses
        for address in sorted(addresses(manifest,target=target,build_dir=out)):
            at=address-BASE
            if at<0 or at+32>len(original):raise ValueError('native call outside official EG')
            windows.append(dict(name='native-call',address=hex(address),bytes=32,sha256=hashlib.sha256(original[at:at+32]).hexdigest()))
        manifest['native_binding_windows']=windows
    (out / "build.json").write_text(json.dumps(manifest,indent=2))
    print(json.dumps({k:manifest[k] for k in ("sha256","code_bytes","flashable","qualification")},indent=2))


if __name__=="__main__":
    main()
