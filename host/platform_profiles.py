"""Independent firmware identities and named ABI bindings, owned implementation.

Generated fingerprints come from a complete hash-pinned original image. A
generated fingerprint is not evidence of an ABI: the references below name
the existing original-code ABI checks. No NLoader source is used.
"""
import hashlib
import json
import struct
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
BASE=0x40160000
FENESTRA_VERSION='1.0.0'
FENESTRA_RELEASE='v1.0'
PORTABLE_MODULE_IDENTITY='291935340688d84ad805ade415ed1e13c18f760129bf3d2f228a91183d4281c7'

SHARED_BOOT_FILENAME='BOOT.BIN'

def firmware_tag(sha256_hex:str)->str:
    if not isinstance(sha256_hex,str) or len(sha256_hex)!=64:raise ValueError('expected 64-hex SHA-256')
    bytes.fromhex(sha256_hex)
    return sha256_hex[:6].upper()

def boot_filename(sha256_hex:str='')->str:
    """Single shared byte-identical Core filename on slot 0 (FENESTRA/BOOT.BIN)."""
    if sha256_hex:
        firmware_tag(sha256_hex)
    return SHARED_BOOT_FILENAME

def port_target_tag(target:str,sha256_hex:str)->str:
    return f'P_{firmware_tag(sha256_hex)}'

def validate_unique_firmware_tags(profiles=None)->dict:
    """Reject colliding 24-bit per-firmware card tags across profiles (DIST-03)."""
    table=PROFILES if profiles is None else profiles
    seen={}
    for name,cfg in sorted(table.items()):
        tag=firmware_tag(cfg['sha256'])
        if tag in seen and table[seen[tag]]['sha256']!=cfg['sha256']:
            raise ValueError(f'24-bit firmware tag collision {tag}: {seen[tag]} vs {name}')
        seen[tag]=name
    return seen
def native_optimization(source):
    """Shared size policy for cold control/UI code; native hot paths stay O2."""
    cold=('src/platform.c','src/platform_bindings.c','src/platform_ui_events.c',
        'src/platform_ui_snapshot.c','src/platform_ui_store.c','src/platform_native.c','src/binding_store.c',
        'src/native_ui.c','src/native_ui_build.c','src/native_ui_values.c',
        'src/native_ui_routes.c','src/native_ui_pager.c','src/native_ui_editor.c','src/tasks.c',
        'src/native_resources.c','src/native_res_files.c','src/native_res_mapping.c',
        'src/native_res_events.c','src/worker_wait.c','src/capacity.c','src/slot_pool.c',
        'src/module_manager.c','src/native_modules.c',
        'src/platform/common/port_card.c','src/platform/common/port_module_stage.c',
        'src/platform/common/port_services.c','src/platform/common/port_state.c',
        'src/platform/common/port_ptp_shell.c','src/platform/common/port_loader.c',
        'src/platform/common/port_lifecycle.c','src/platform/common/port_about_ui.c',
        'src/platform/common/port_module_ui.c','src/platform/common/port_menu_ui.c',
        'src/platform/z9_c532/hal_profile.c','src/platform/z63_c201/hal_profile.c',
        'src/platform/zr_c110/hal_profile.c','src/platform/zr_c110/zr_features.c',
        'src/startup.c','src/startup_files.c','src/startup_service.c',
        'src/platform/zr_c110/capture_menu.c',
        'src/platform/zr_c110/capture_hooks.c','src/platform/zr_c110/capture_quick.c',
        'src/platform/zr_c110/event_trace.c','src/platform/zr_c110/event_trace_native.c',
        'src/platform/zr_c110/sensor_trace.c','src/platform/zr_c110/sensor_trace_native.c',
        'src/platform/zr_c110/frame_debug.c',
        'src/platform/zr_c110/observation.c',
        'src/debug.c','src/observation.c','src/settings.c',
        'src/platform/zr_c110/rtos_shell.c','src/platform/zr_c110/rtos_debug.c',
        'src/native_nor_redirect.c','src/native_nor.c','src/native_nor_cpu.c',
        'src/native_rtos.c','src/native_linux.c','src/native_rtos_monitor.c',
        'src/hook_vm.c','src/hooks.c','src/module.c','src/services.c','src/module_bus.c',
        'src/ui_document.c','src/video_configuration.c','src/capture_profile.c',
        'src/overlay.c','src/overlay_bulk.c','src/overlay_file.c',
        'src/native_scene.c','src/native_display.c','src/native_display_restore.c','src/native_display_vg.c','src/native_font.c',
        'src/native_menu.c','src/native_ui_reader.c','src/native_editor.c',
        'src/extensions.c','src/extensions_providers.c','src/extensions_streams.c','src/ptp.c','src/resident.c','src/mmu_geometry.c','src/native_mmu_engine.c',
        'src/nvm_virtual.c','src/nvm_virtual_codec.c','src/card_safe_format.c','src/core_runtime.c')
    return '-Oz' if source in cold else '-O2'

PROFILES={
 'zr-c110':dict(model='Nikon ZR',version='C 1.10',bytes=88157349,
  nor_layout_offset=0x53b3280,
  sha256='606d6116dc8e1560fb1608743a18840e0f7ab2617d11bcf02af025405aca1542',
  module_identity='43bf4f5f1278fa6b0a551ceb6fa4ee749dc74bbc8a5ef4fba19b30062184e546',
  functions={'rtos.memory.allocate':0x40f41084,'rtos.task.create':0x4018507c,'rtos.task.resume':0x401855f8,'rtos.task.delay':0x40187b18,
   'camera.card.open':0x402e883c,'camera.card.read':0x402e8a0c,'camera.card.close':0x402e889c,
   'camera.card.seek64':0x402e8c34,
   'camera.menu.page.get':0x403e876c,'camera.menu.text.get':0x4033a66c,
   'camera.ui.editor.init':0x40641f9c,'camera.ui.editor.read':0x40644098,
   'camera.ui.editor.insert-byte':0x40645638,'camera.ui.editor.delete-byte':0x406441fc,'camera.ui.editor.hit':0x406457dc,
   'camera.ui.text.measure':0x4032a618,'camera.ui.text.align':0x404012a4,
   'camera.ui.bounds.get':0x4032a4f4,'camera.ui.bounds.set':0x4032a490,
   'camera.card.directory.open':0x402e8fb8,'camera.card.directory.next':0x402e9068,
   'camera.card.directory.close':0x402e90b8,'camera.card.rename':0x402e8d48,'camera.card.write':0x402e8ad0,'native.string.length':0x41486740,
   'rtos.memory.release':0x40f410c4,
   'rtos.mmu.map':0x4016eb68,'rtos.mmu.unmap':0x4016eba0,'rtos.mmu.protect':0x4016eb0c,
   'rtos.mmu.context.map':0x40172b88,'rtos.mmu.context.unmap':0x40172380,
   'rtos.mmu.context.protect':0x401731c0,'rtos.mmu.context.walk':0x40172608,
   'rtos.mmu.context.translate':0x40173098,'rtos.mmu.context.attributes':0x40173104,
   'rtos.mmu.translate':0x4016eea4,'rtos.mmu.attributes':0x4016f0f4,'rtos.mmu.mapped':0x4016f0bc,'rtos.mmu.invalidate':0x4016f178,
   'rtos.mmu.invalidate-all':0x4016f1d0,
   'rtos.irq.register':0x4016c8f4,'rtos.irq.register-affinity':0x4016c918,'rtos.irq.unregister':0x4016c938,
   'rtos.irq.disable':0x4016c9c4,'rtos.irq.enable':0x4016c9e4,'rtos.irq.status':0x4016ca04,
   'rtos.irq.priority-levels':0x4016ca78,'rtos.irq.limit':0x4016caa8,
   'rtos.irq.priority.get':0x4016cac0,'rtos.irq.priority.set':0x4016cb24,
   'rtos.irq.trigger.get':0x4016cb48,'rtos.irq.trigger.set':0x4016cb9c,
   'rtos.irq.pending.set':0x4016cc2c,'rtos.irq.pending.clear':0x4016cbe8,'rtos.irq.pending.is-set':0x4016cc70,
   'rtos.irq.affinity.set':0x4016cd78,'rtos.irq.affinity.get':0x4016cdc4,
   'rtos.mutex.create':0x4017f8dc,'rtos.mutex.delete':0x4017fad0,
   'rtos.mutex.lock':0x4017fd24,'rtos.mutex.try-lock':0x40180004,
   'rtos.mutex.lock-timeout':0x401801f8,'rtos.mutex.unlock':0x401805a4,
   'rtos.spinlock.init':0x40173b9c,'rtos.spinlock.try-lock':0x40173c60,'rtos.spinlock.unlock':0x40173d04,
   'rtos.semaphore.create':0x40180e68,'rtos.semaphore.delete':0x40181044,
   'rtos.semaphore.signal':0x40181200,'rtos.semaphore.signal-irq':0x401813fc,
   'rtos.semaphore.wait':0x401815e4,'rtos.semaphore.poll':0x40181778,
   'rtos.semaphore.wait-timeout':0x40181898,
   'rtos.context.is-irq':0x401834a8,'rtos.event.create':0x4017b254,'rtos.event.delete':0x4017b420,
   'rtos.event.set':0x4017b5dc,'rtos.event.set-irq':0x4017b79c,
   'rtos.event.clear-keep':0x4017b95c,'rtos.event.clear-keep-irq':0x4017ba74,'rtos.event.wait':0x4017c040,
   'camera.sensor.resource.set':0x41355460,'camera.sensor.power':0x4114bad0,
   'camera.sensor.cold-init':0x4135ecf4,'camera.sensor.spi.write':0x413521d4,'camera.sensor.spi.read':0x41352370},
  tables={'camera.ui.editor.template':(0xa02927188,96),'rtos.irq.controller':(0xa059a2ec0,0x2338),'rtos.mmu.context':(0xa059aa3a0,0x58),'camera.menu.page-roots':(0xa034dfc20,56),'camera.locale.font-root':(0xa030fafa8,8),'camera.video.correction.records':(0xa029c96d0,64),'camera.sensor.table-pointer':(0xa057b0340,8)},
  native_pages=dict(first=84296264,stop=0x749,kinds={2:1518,0:3,3:147,5:196}),
  port=dict(
   HEAP_ALLOCATE=0x40f41084,HEAP_RELEASE=0x40f410c4,
   TASK_CREATE=0x4018507c,TASK_RESUME=0x401855f8,TASK_DELAY=0x40187b18,
   CARD_OPEN=0x402e883c,CARD_READ=0x402e8a0c,CARD_WRITE=0x402e8ad0,
   CARD_CLOSE=0x402e889c,CARD_UNLINK=0x402e8d98,
   CARD_DIR_OPEN=0x402e8fb8,CARD_DIR_NEXT=0x402e9068,CARD_DIR_CLOSE=0x402e90b8,
   EVT_CREATE_2ND=1,EVT_INIT_2ND=6,EVT_SHUTDOWN=8,EVT_SHUTDOWN_CANCEL=9,
   EVT_ALL_APP_READY=18,EVT_APP_READY_SYNC=19,EVT_APP_READY=20,EVT_CARD_MOUNT=25,
   SETUP_PAGE_ID=708,SETUP_DESCRIPTOR=0xa028e70d0,SETUP_HEADER=0x4403fae0,
   SETUP_ROWS=0x4403fbf0,SETUP_EVENTS=0x44040510,
   SETUP_STOCK_ROW_COUNT=53,SETUP_TEMPLATE_ROW_INDEX=50,
   SETUP_FIRST_TEXT_ID=645,SETUP_TEMPLATE_TEXT_ID=901,
   STOCK_TEXT_COUNT=3479,STOCK_LANGUAGE_COUNT=30,
   PAGE_ROOTS=0xa034dfc20,TEXT_COUNT_ADDR=0xa028232bc,LOCALE_INDEX_ADDR=0xa030faed8,
   TEXT_POOL_ROOT=0xa030fafa0,FONT_MAP_ROOT=0xa030fafa8,
   TEXT_OFFSETS_ROOT=0xa030fafb0,TEXT_ATTR_ROOT=0xa030fafb8,
   MENU_NAV_TABLE=0x43f77ce8,MENU_STAY_SELECTOR=0x749,MENU_BACK_SELECTOR=0x74a,
   MENU_BACK_CALLBACK=0x403be318,MENU_NAVIGATE_GROUP=0x403b9c74,
   GUI_MUTEX=0xa034e7200,GUI_LOCK_FN=0x40f40c30,GUI_UNLOCK_FN=0x40f40bdc,
   GUI_CURRENT_PAGE=0x403e8e8c,GUI_FIND_ROW=0x40400330,GUI_ROW_CHILD=0x404012d0,
   GUI_MARK_DIRTY=0x40401060,GUI_COMPOSITOR_SUBMIT=0x403ff6b0,GUI_COMPOSITOR_CTX=0x403ff64c,
   GUI_VALUE_CHILD_ID=0x4fb1,GUI_ARROW_CHILD_ID=0x4fb2,GUI_TITLE_CHILD_ID=0x4fb7,
   GUI_ROW_STRIDE=0x148,GUI_VALUE_STRIDE=0x120,
   FONT_LOCK_FN=0x402f08f8,FONT_UNLOCK_FN=0x402f090c,FONT_ENGINE_PTR=0xa0305bbe8,
   FONT_SELECT_FN=0x408d72b8,FONT_PREPARE_FN=0x408d67e8,
   FONT_FALLBACK_DATA=0x42ea7481,FONT_FALLBACK_BYTES=170765,
   FONT_MEASURE_FN=0x408e2050,FONT_SET_LAYOUT_FN=0x408e17dc,
   PTP_VERSION_CODE=110),
  zplugin=dict(vendor='Nikon',model='ZR',firmware=(1<<16)|10,region='nor-eg',region_id=1,
   base=0x160000,unit_bytes=0x20000,name='zr-fenestra-c110.zplugin',loader_name='zr-fenestra-c110-loader.zplugin'),
  ptp_identity=(('ZR',),('1.10','V1.10')),
  card_boot_hooks=(0x4090e1f0,0x40913680,0x40913620),
  card_capacity=dict(
   chain=[(0x402e8878,0x4090c41c),(0x4090c45c,0x4090e1c0),(0x4090e210,0x4090fd2c)],
   loop=0x4090fd7c,error=0x4090e238),
  capture_provider=dict(name='camera.video.configuration',symbol='fx_c110_capture_resource',
   version=3,conditional='FX_C110_CAPTURE_EXPERIMENT'),
  build=dict(
   builder='build_c110_menu.py',candidate_file='c110-menu.snapshot',candidate_sha_key='sha256',
   elf_file='menu.elf',bin_file='menu.bin',
   debug_identity_header='c110_debug_identity.h',debug_identity_symbol='fx_c110_debug_identity',
   supports_native_capture=True,supports_trace_hooks=True,
   capture_trampolines_module='c110_capture_trampolines',card_port_attach='fx_c110_card_port_attach',
   record_identity=110,
   verify_mode='c110-menu',
   native_namespace=dict(root=0xa034dfc20,navigate=0x403bba78,apply=0x403b9c74,prefix='fx_c110',
    image='c110-menu.snapshot',code='c110-menu.bin')),
  abi_evidence=['docs/porting.md','host/verify_platform_build.py','host/verify_native_namespace.py']),
 'zr-c200':dict(model='Nikon ZR',version='C 2.00',bytes=89067221,
  nor_layout_offset=0x5491ce0,
  sha256='3816aedfb282d43a789621a7ace741ef3c2696ea318c35a29f2fdac214682978',
  module_identity='3816aedfb282d43a789621a7ace741ef3c2696ea318c35a29f2fdac214682978',
  functions={'rtos.memory.allocate':0x40f4135c,'rtos.task.create':0x4018507c,'rtos.task.resume':0x401855f8,'rtos.task.delay':0x40187b18,
   'camera.card.open':0x402e88e4,'camera.card.read':0x402e8afc,'camera.card.close':0x402e898c,
   'camera.card.seek64':0x402e8d24,
   'camera.menu.page.get':0x403e8a24,'camera.menu.text.get':0x4033a7a0,
   'camera.ui.editor.init':0x40643910,'camera.ui.editor.read':0x40645a0c,
   'camera.ui.editor.insert-byte':0x40646fac,'camera.ui.editor.delete-byte':0x40645b70,'camera.ui.editor.hit':0x40647150,
   'camera.ui.text.measure':0x4032a74c,'camera.ui.text.align':0x4040155c,
   'camera.ui.bounds.get':0x4032a628,'camera.ui.bounds.set':0x4032a5c4,
   'camera.card.directory.open':0x402e90a8,'camera.card.directory.next':0x402e9158,
   'camera.card.directory.close':0x402e91a8,'camera.card.rename':0x402e8e38,'camera.card.write':0x402e8bc0,'native.string.length':0x41489280,
   'rtos.memory.release':0x40f4139c,
   'rtos.mmu.map':0x4016eb68,'rtos.mmu.unmap':0x4016eba0,'rtos.mmu.protect':0x4016eb0c,
   'rtos.mmu.context.map':0x40172b88,'rtos.mmu.context.unmap':0x40172380,
   'rtos.mmu.context.protect':0x401731c0,'rtos.mmu.context.walk':0x40172608,
   'rtos.mmu.context.translate':0x40173098,'rtos.mmu.context.attributes':0x40173104,
   'rtos.mmu.translate':0x4016eea4,'rtos.mmu.attributes':0x4016f0f4,'rtos.mmu.mapped':0x4016f0bc,'rtos.mmu.invalidate':0x4016f178,
   'rtos.mmu.invalidate-all':0x4016f1d0,
   'rtos.irq.register':0x4016c8f4,'rtos.irq.register-affinity':0x4016c918,'rtos.irq.unregister':0x4016c938,
   'rtos.irq.disable':0x4016c9c4,'rtos.irq.enable':0x4016c9e4,'rtos.irq.status':0x4016ca04,
   'rtos.irq.priority-levels':0x4016ca78,'rtos.irq.limit':0x4016caa8,
   'rtos.irq.priority.get':0x4016cac0,'rtos.irq.priority.set':0x4016cb24,
   'rtos.irq.trigger.get':0x4016cb48,'rtos.irq.trigger.set':0x4016cb9c,
   'rtos.irq.pending.set':0x4016cc2c,'rtos.irq.pending.clear':0x4016cbe8,'rtos.irq.pending.is-set':0x4016cc70,
   'rtos.irq.affinity.set':0x4016cd78,'rtos.irq.affinity.get':0x4016cdc4,
   'rtos.mutex.create':0x4017f8dc,'rtos.mutex.delete':0x4017fad0,
   'rtos.mutex.lock':0x4017fd24,'rtos.mutex.try-lock':0x40180004,
   'rtos.mutex.lock-timeout':0x401801f8,'rtos.mutex.unlock':0x401805a4,
   'rtos.spinlock.init':0x40173b9c,'rtos.spinlock.try-lock':0x40173c60,'rtos.spinlock.unlock':0x40173d04,
   'rtos.semaphore.create':0x40180e68,'rtos.semaphore.delete':0x40181044,
   'rtos.semaphore.signal':0x40181200,'rtos.semaphore.signal-irq':0x401813fc,
   'rtos.semaphore.wait':0x401815e4,'rtos.semaphore.poll':0x40181778,
   'rtos.semaphore.wait-timeout':0x40181898,
   'rtos.context.is-irq':0x401834a8,'rtos.event.create':0x4017b254,'rtos.event.delete':0x4017b420,
   'rtos.event.set':0x4017b5dc,'rtos.event.set-irq':0x4017b79c,
   'rtos.event.clear-keep':0x4017b95c,'rtos.event.clear-keep-irq':0x4017ba74,'rtos.event.wait':0x4017c040,
   'camera.sensor.resource.set':0x41357f14,'camera.sensor.power':0x4114daa4,
   'camera.sensor.cold-init':0x41361760,'camera.sensor.spi.write':0x41354c88,'camera.sensor.spi.read':0x41354e24},
  tables={'camera.ui.editor.template':(0xa029278a0,96),'rtos.irq.controller':(0xa05acdec0,0x2338),'rtos.mmu.context':(0xa05ad53a0,0x58),'camera.menu.page-roots':(0xa035b20a0,56),'camera.locale.font-root':(0xa031ccfa8,8),'camera.video.correction.records':(0xa029ca468,64),'camera.sensor.table-pointer':(0xa058db040,8)},
  native_pages=dict(first=0x5070960,stop=0x74c,kinds={2:1521,0:3,3:147,5:196}),
  port=dict(
   HEAP_ALLOCATE=0x40f4135c,HEAP_RELEASE=0x40f4139c,
   TASK_CREATE=0x4018507c,TASK_RESUME=0x401855f8,TASK_DELAY=0x40187b18,
   CARD_OPEN=0x402e88e4,CARD_READ=0x402e8afc,CARD_WRITE=0x402e8bc0,
   CARD_CLOSE=0x402e898c,CARD_UNLINK=0x402e8e88,
   CARD_DIR_OPEN=0x402e90a8,CARD_DIR_NEXT=0x402e9158,CARD_DIR_CLOSE=0x402e91a8,
   EVT_CREATE_2ND=1,EVT_INIT_2ND=6,EVT_SHUTDOWN=8,EVT_SHUTDOWN_CANCEL=9,
   EVT_ALL_APP_READY=18,EVT_APP_READY_SYNC=19,EVT_APP_READY=20,EVT_CARD_MOUNT=25,
   SETUP_PAGE_ID=708,SETUP_DESCRIPTOR=0xa028e7770,SETUP_HEADER=0x4404b530,
   SETUP_ROWS=0x4404b640,SETUP_EVENTS=0x4404bf60,
   SETUP_STOCK_ROW_COUNT=53,SETUP_TEMPLATE_ROW_INDEX=50,
   SETUP_FIRST_TEXT_ID=645,SETUP_TEMPLATE_TEXT_ID=901,
   STOCK_TEXT_COUNT=3491,STOCK_LANGUAGE_COUNT=30,
   PAGE_ROOTS=0xa035b20a0,TEXT_COUNT_ADDR=0xa028232bc,LOCALE_INDEX_ADDR=0xa031cced8,
   TEXT_POOL_ROOT=0xa031ccfa0,FONT_MAP_ROOT=0xa031ccfa8,
   TEXT_OFFSETS_ROOT=0xa031ccfb0,TEXT_ATTR_ROOT=0xa031ccfb8,
   MENU_NAV_TABLE=0x43f83738,MENU_STAY_SELECTOR=0x74c,MENU_BACK_SELECTOR=0x74d,
   MENU_BACK_CALLBACK=0x403be5c8,MENU_NAVIGATE_GROUP=0x403b9f1c,
   GUI_MUTEX=0xa035b96a8,GUI_LOCK_FN=0x40f40f08,GUI_UNLOCK_FN=0x40f40eb4,
   GUI_CURRENT_PAGE=0x403e9144,GUI_FIND_ROW=0x404005e8,GUI_ROW_CHILD=0x40401588,
   GUI_MARK_DIRTY=0x40401318,GUI_COMPOSITOR_SUBMIT=0x403ff968,GUI_COMPOSITOR_CTX=0x403ff904,
   GUI_VALUE_CHILD_ID=0x4fb1,GUI_ARROW_CHILD_ID=0x4fb2,GUI_TITLE_CHILD_ID=0x4fb7,
   GUI_ROW_STRIDE=0x148,GUI_VALUE_STRIDE=0x120,
   FONT_LOCK_FN=0x402f09e8,FONT_UNLOCK_FN=0x402f09fc,FONT_ENGINE_PTR=0xa0312dbe8,
   FONT_SELECT_FN=0x408d9138,FONT_PREPARE_FN=0x408d8668,
   FONT_FALLBACK_DATA=0x42ea7844,FONT_FALLBACK_BYTES=170765,
   FONT_MEASURE_FN=0x408e3ed0,FONT_SET_LAYOUT_FN=0x408e365c,
   PTP_VERSION_CODE=200),
  zplugin=dict(vendor='Nikon',model='ZR',firmware=(2<<16)|0,region='nor-eg',region_id=1,
   base=0x160000,unit_bytes=0x20000,name='zr-fenestra-c200.zplugin',loader_name='zr-fenestra-c200-loader.zplugin'),
  ptp_identity=(('ZR',),('2.00','V2.00')),
  card_boot_hooks=(0x4091016c,0x40915640,0x409155e0),
  card_capacity=dict(
   chain=[(0x402e8920,0x4090e330),(0x4090e370,0x4091013c),(0x4091018c,0x40911cec)],
   loop=0x40911d3c,error=0x409101b4),
  capture_provider=None,
  build=dict(
   builder='build_c110_menu.py',candidate_file='c110-menu.snapshot',candidate_sha_key='sha256',
   elf_file='menu.elf',bin_file='menu.bin',
   debug_identity_header='c110_debug_identity.h',debug_identity_symbol='fx_c110_debug_identity',
   supports_native_capture=False,supports_trace_hooks=False,
   capture_trampolines_module=None,card_port_attach='fx_c110_card_port_attach',
   record_identity=200,
   verify_mode='c110-menu',
   native_namespace=dict(root=0xa035b20a0,navigate=0x403bbd20,apply=0x403b9f1c,prefix='fx_c110',
    image='c110-menu.snapshot',code='c110-menu.bin')),
  abi_evidence=['docs/porting.md','host/verify_platform_build.py','host/verify_native_namespace.py']),
 'z9-c532':dict(model='Nikon Z9',version='C 5.32',bytes=81823629,
  nor_layout_offset=0x4db9d80,
  sha256='6380ded18395ce11cb327c766721274c85127d2cf1a1e887ee60e3d156810bdd',
  module_identity='6380ded18395ce11cb327c766721274c85127d2cf1a1e887ee60e3d156810bdd',
  functions={'rtos.memory.allocate':0x40d30458,'rtos.task.create':0x40185064,'rtos.task.resume':0x401855e0,'rtos.task.delay':0x40187b00,
   'camera.card.open':0x402dc960,'camera.card.read':0x402dcb30,'camera.card.close':0x402dc9c0,
   'camera.card.seek64':0x402dcd50,
   'camera.menu.page.get':0x403d6618,'camera.menu.text.get':0x4032e57c,
   'camera.ui.editor.init':0x4060ae34,'camera.ui.editor.read':0x4060cf30,
   'camera.ui.editor.insert-byte':0x4060e4d0,'camera.ui.editor.delete-byte':0x4060d094,'camera.ui.editor.hit':0x4060e674,
   'camera.ui.text.measure':0x4031e87c,'camera.ui.text.align':0x403ecbc4,
   'camera.ui.bounds.get':0x4031e758,'camera.ui.bounds.set':0x4031e6f4,
   'camera.card.directory.open':0x402dd0d4,'camera.card.directory.next':0x402dd184,
   'camera.card.directory.close':0x402dd1d4,'camera.card.rename':0x402dce64,'camera.card.write':0x402dcbf4,
   'rtos.memory.release':0x40d30498,
   'rtos.mmu.map':0x4016eb68,'rtos.mmu.unmap':0x4016eba0,'rtos.mmu.protect':0x4016eb0c,
   'rtos.mmu.context.map':0x40172b88,'rtos.mmu.context.unmap':0x40172380,
   'rtos.mmu.context.protect':0x401731c0,'rtos.mmu.context.walk':0x40172608,
   'rtos.mmu.context.translate':0x40173098,'rtos.mmu.context.attributes':0x40173104,
   'rtos.mmu.translate':0x4016eea4,'rtos.mmu.attributes':0x4016f0f4,'rtos.mmu.mapped':0x4016f0bc,'rtos.mmu.invalidate':0x4016f178,
   'rtos.mmu.invalidate-all':0x4016f1d0,
   'rtos.irq.register':0x4016c8f4,'rtos.irq.register-affinity':0x4016c918,'rtos.irq.unregister':0x4016c938,
   'rtos.irq.disable':0x4016c9c4,'rtos.irq.enable':0x4016c9e4,'rtos.irq.status':0x4016ca04,
   'rtos.irq.priority-levels':0x4016ca78,'rtos.irq.limit':0x4016caa8,
   'rtos.irq.priority.get':0x4016cac0,'rtos.irq.priority.set':0x4016cb24,
   'rtos.irq.trigger.get':0x4016cb48,'rtos.irq.trigger.set':0x4016cb9c,
   'rtos.irq.pending.set':0x4016cc2c,'rtos.irq.pending.clear':0x4016cbe8,'rtos.irq.pending.is-set':0x4016cc70,
   'rtos.irq.affinity.set':0x4016cd78,'rtos.irq.affinity.get':0x4016cdc4,
   'rtos.mutex.create':0x4017f8dc,'rtos.mutex.delete':0x4017fad0,
   'rtos.mutex.lock':0x4017fd24,'rtos.mutex.try-lock':0x40180004,
   'rtos.mutex.lock-timeout':0x401801f8,'rtos.mutex.unlock':0x4018058c,
   'rtos.spinlock.init':0x40173b9c,'rtos.spinlock.try-lock':0x40173c60,'rtos.spinlock.unlock':0x40173d04,
   'rtos.semaphore.create':0x40180e50,'rtos.semaphore.delete':0x4018102c,
   'rtos.semaphore.signal':0x401811e8,'rtos.semaphore.signal-irq':0x401813e4,
   'rtos.semaphore.wait':0x401815cc,'rtos.semaphore.poll':0x40181760,
   'rtos.semaphore.wait-timeout':0x40181880,
   'rtos.context.is-irq':0x40183490,'rtos.event.create':0x4017b254,'rtos.event.delete':0x4017b420,
   'rtos.event.set':0x4017b5dc,'rtos.event.set-irq':0x4017b79c,
   'rtos.event.clear-keep':0x4017b95c,'rtos.event.clear-keep-irq':0x4017ba74,'rtos.event.wait':0x4017c040,
   'camera.sensor.resource.set':0x4115cbf4,'camera.sensor.power':0x40f5f1bc,
   'camera.sensor.cold-init':0x41166c78,'camera.sensor.spi.write':0x4117cd20,'camera.sensor.spi.read':0x4117cebc},
  tables={'camera.ui.editor.template':(0xa0290c7f0,96),'rtos.irq.controller':(0xa04e05820,0x2338),'rtos.mmu.context':(0xa04e0cd00,0x58),'camera.menu.page-roots':(0xa032d5de8,56),'camera.locale.font-root':(0xa02f4ab30,8),'camera.sensor.table-pointer':(0xa04c22980,8)},
  native_pages=dict(first=79632912,stop=0x6b8,kinds={2:1396,0:3,3:143,5:177}),
  port=dict(
   HEAP_ALLOCATE=0x40d30458,HEAP_RELEASE=0x40d30498,
   TASK_CREATE=0x40185064,TASK_RESUME=0x401855e0,TASK_DELAY=0x40187b00,
   CARD_OPEN=0x402dc960,CARD_READ=0x402dcb30,CARD_WRITE=0x402dcbf4,
   CARD_CLOSE=0x402dc9c0,CARD_UNLINK=0x402dceb4,
   CARD_DIR_OPEN=0x402dd0d4,CARD_DIR_NEXT=0x402dd184,CARD_DIR_CLOSE=0x402dd1d4,
   EVT_CREATE_2ND=0,EVT_INIT_2ND=5,EVT_SHUTDOWN=7,EVT_SHUTDOWN_CANCEL=8,
   EVT_ALL_APP_READY=17,EVT_APP_READY_SYNC=18,EVT_APP_READY=19,EVT_CARD_MOUNT=24,
   SETUP_PAGE_ID=638,SETUP_DESCRIPTOR=0xa028d1a10,SETUP_HEADER=0x4317e310,
   SETUP_ROWS=0x4317e420,SETUP_EVENTS=0x4317ebe0,
   SETUP_STOCK_ROW_COUNT=45,SETUP_TEMPLATE_ROW_INDEX=42,
   SETUP_FIRST_TEXT_ID=651,SETUP_TEMPLATE_TEXT_ID=906,
   STOCK_TEXT_COUNT=3204,STOCK_LANGUAGE_COUNT=29,
   PAGE_ROOTS=0xa032d5de8,TEXT_COUNT_ADDR=0xa02822824,LOCALE_INDEX_ADDR=0,
   TEXT_POOL_ROOT=0xa02f4ab28,FONT_MAP_ROOT=0xa02f4ab30,
   TEXT_OFFSETS_ROOT=0xa02f4ab38,TEXT_ATTR_ROOT=0xa02f4ab40,
   MENU_NAV_TABLE=0x43014bb8,MENU_STAY_SELECTOR=0x6b8,MENU_BACK_SELECTOR=0x6b9,
   MENU_BACK_CALLBACK=0,MENU_NAVIGATE_GROUP=0x403adbac,
   GUI_MUTEX=0xa032dcb98,GUI_LOCK_FN=0x40d30004,GUI_UNLOCK_FN=0x40d2ffb0,
   GUI_CURRENT_PAGE=0x403d6d38,GUI_FIND_ROW=0x40325fac,GUI_ROW_CHILD=0x4031fa5c,
   GUI_MARK_DIRTY=0x403ec980,GUI_COMPOSITOR_SUBMIT=0x403eb0dc,GUI_COMPOSITOR_CTX=0x403eb078,
   GUI_VALUE_CHILD_ID=0x4bec,GUI_ARROW_CHILD_ID=0x4bed,GUI_TITLE_CHILD_ID=0x4bf1,
   GUI_ROW_STRIDE=0x140,GUI_VALUE_STRIDE=0x118,
   FONT_LOCK_FN=0x402e4364,FONT_UNLOCK_FN=0x402e4378,FONT_ENGINE_PTR=0xa02eac0e8,
   FONT_SELECT_FN=0x40884508,FONT_PREPARE_FN=0x40883a38,
   FONT_FALLBACK_DATA=0x42271338,FONT_FALLBACK_BYTES=170765,
   FONT_MEASURE_FN=0x4088f2a0,FONT_SET_LAYOUT_FN=0x4088ea2c,
   PTP_VERSION_CODE=532,
   USB_HELPER_0=0x4127d6f0,USB_HELPER_1=0x4127d7b0,USB_HELPER_2=0x4127d188,USB_HELPER_3=0x4127c780),
  zplugin=dict(vendor='Nikon',model='Z9',firmware=(5<<16)|32,region='nor-eg',region_id=1,
   base=0x160000,unit_bytes=0x20000,name='z9-fenestra-c532.zplugin',loader_name='z9-fenestra-c532-loader.zplugin'),
  ptp_identity=(('Z 9','Z9'),('5.32','V5.32')),
  card_boot_hooks=(0x408bb228,0x408c0674,0x408c0614),
  card_capacity=dict(
   chain=[(0x402dc99c,0x408b94f8),(0x408b9538,0x408bb1f8),(0x408bb248,0x408bcd54)],
   loop=0x408bcda4,error=0x408bb270),
  capture_provider=None,
  build=dict(
   builder='build_z9_core.py',candidate_file='z9-core.main',candidate_sha_key='candidate_sha256',
   elf_file='core.elf',bin_file='core.bin',
   debug_identity_header='z9_debug_identity.h',debug_identity_symbol='fx_z9_debug_build',
   supports_native_capture=False,supports_trace_hooks=False,
   capture_trampolines_module=None,card_port_attach='fx_z9_card_port_attach',
   record_identity=0x00090532,
   verify_mode='standard-core',
   core_hooks=dict(
    base={0x403d6618:'fx_z9_menu_page',0x4032e57c:'fx_z9_menu_text',
          0x40d65a98:'fx_z9_system_dispatch',0x403afa44:'fx_z9_menu_navigate'},
    ptp={0x407e2e0c:('fx_z9_ptp_lookup','fx_z9_ptp_original_lookup'),
         0x407e1834:('fx_z9_ptp_session','fx_z9_ptp_original_session'),
         0x4035705c:('fx_z9_ptp_operations','fx_z9_ptp_original_operations')},
    rtos=(0x40c05714,'fx_z9_rtos_printf','fx_z9_rtos_original_printf')),
   native_namespace=dict(root=0xa032d5de8,navigate=0x403afa44,apply=0x403adbac,prefix='fx_z9',
    image='z9-core.main',code='core.bin')),
  abi_evidence=['docs/porting.md','host/verify_platform_build.py','host/verify_native_namespace.py']),
 'z9-c533':dict(model='Nikon Z9',version='C 5.33',bytes=81823629,
  nor_layout_offset=0x4db9d80,
  sha256='21ee53fe528b05099719723396134c8adf76a4491c33de61cc89c0ce4a872010',
  module_identity='21ee53fe528b05099719723396134c8adf76a4491c33de61cc89c0ce4a872010',
  functions={'rtos.memory.allocate':0x40d30458,'rtos.task.create':0x40185064,'rtos.task.resume':0x401855e0,'rtos.task.delay':0x40187b00,
   'camera.card.open':0x402dc960,'camera.card.read':0x402dcb30,'camera.card.close':0x402dc9c0,
   'camera.card.seek64':0x402dcd50,
   'camera.menu.page.get':0x403d6618,'camera.menu.text.get':0x4032e57c,
   'camera.ui.editor.init':0x4060ae34,'camera.ui.editor.read':0x4060cf30,
   'camera.ui.editor.insert-byte':0x4060e4d0,'camera.ui.editor.delete-byte':0x4060d094,'camera.ui.editor.hit':0x4060e674,
   'camera.ui.text.measure':0x4031e87c,'camera.ui.text.align':0x403ecbc4,
   'camera.ui.bounds.get':0x4031e758,'camera.ui.bounds.set':0x4031e6f4,
   'camera.card.directory.open':0x402dd0d4,'camera.card.directory.next':0x402dd184,
   'camera.card.directory.close':0x402dd1d4,'camera.card.rename':0x402dce64,'camera.card.write':0x402dcbf4,
   'rtos.memory.release':0x40d30498,
   'rtos.mmu.map':0x4016eb68,'rtos.mmu.unmap':0x4016eba0,'rtos.mmu.protect':0x4016eb0c,
   'rtos.mmu.context.map':0x40172b88,'rtos.mmu.context.unmap':0x40172380,
   'rtos.mmu.context.protect':0x401731c0,'rtos.mmu.context.walk':0x40172608,
   'rtos.mmu.context.translate':0x40173098,'rtos.mmu.context.attributes':0x40173104,
   'rtos.mmu.translate':0x4016eea4,'rtos.mmu.attributes':0x4016f0f4,'rtos.mmu.mapped':0x4016f0bc,'rtos.mmu.invalidate':0x4016f178,
   'rtos.mmu.invalidate-all':0x4016f1d0,
   'rtos.irq.register':0x4016c8f4,'rtos.irq.register-affinity':0x4016c918,'rtos.irq.unregister':0x4016c938,
   'rtos.irq.disable':0x4016c9c4,'rtos.irq.enable':0x4016c9e4,'rtos.irq.status':0x4016ca04,
   'rtos.irq.priority-levels':0x4016ca78,'rtos.irq.limit':0x4016caa8,
   'rtos.irq.priority.get':0x4016cac0,'rtos.irq.priority.set':0x4016cb24,
   'rtos.irq.trigger.get':0x4016cb48,'rtos.irq.trigger.set':0x4016cb9c,
   'rtos.irq.pending.set':0x4016cc2c,'rtos.irq.pending.clear':0x4016cbe8,'rtos.irq.pending.is-set':0x4016cc70,
   'rtos.irq.affinity.set':0x4016cd78,'rtos.irq.affinity.get':0x4016cdc4,
   'rtos.mutex.create':0x4017f8dc,'rtos.mutex.delete':0x4017fad0,
   'rtos.mutex.lock':0x4017fd24,'rtos.mutex.try-lock':0x40180004,
   'rtos.mutex.lock-timeout':0x401801f8,'rtos.mutex.unlock':0x4018058c,
   'rtos.spinlock.init':0x40173b9c,'rtos.spinlock.try-lock':0x40173c60,'rtos.spinlock.unlock':0x40173d04,
   'rtos.semaphore.create':0x40180e50,'rtos.semaphore.delete':0x4018102c,
   'rtos.semaphore.signal':0x401811e8,'rtos.semaphore.signal-irq':0x401813e4,
   'rtos.semaphore.wait':0x401815cc,'rtos.semaphore.poll':0x40181760,
   'rtos.semaphore.wait-timeout':0x40181880,
   'rtos.context.is-irq':0x40183490,'rtos.event.create':0x4017b254,'rtos.event.delete':0x4017b420,
   'rtos.event.set':0x4017b5dc,'rtos.event.set-irq':0x4017b79c,
   'rtos.event.clear-keep':0x4017b95c,'rtos.event.clear-keep-irq':0x4017ba74,'rtos.event.wait':0x4017c040,
   'camera.sensor.resource.set':0x4115cc5c,'camera.sensor.power':0x40f5f224,
   'camera.sensor.cold-init':0x41166ce0,'camera.sensor.spi.write':0x4117cd88,'camera.sensor.spi.read':0x4117cf24},
  tables={'camera.ui.editor.template':(0xa0290c7f0,96),'rtos.irq.controller':(0xa04e05820,0x2338),'rtos.mmu.context':(0xa04e0cd00,0x58),'camera.menu.page-roots':(0xa032d5de8,56),'camera.locale.font-root':(0xa02f4ab30,8),'camera.sensor.table-pointer':(0xa04c22980,8)},
  native_pages=dict(first=79632912,stop=0x6b8,kinds={2:1396,0:3,3:143,5:177}),
  port=dict(
   HEAP_ALLOCATE=0x40d30458,HEAP_RELEASE=0x40d30498,
   TASK_CREATE=0x40185064,TASK_RESUME=0x401855e0,TASK_DELAY=0x40187b00,
   CARD_OPEN=0x402dc960,CARD_READ=0x402dcb30,CARD_WRITE=0x402dcbf4,
   CARD_CLOSE=0x402dc9c0,CARD_UNLINK=0x402dceb4,
   CARD_DIR_OPEN=0x402dd0d4,CARD_DIR_NEXT=0x402dd184,CARD_DIR_CLOSE=0x402dd1d4,
   EVT_CREATE_2ND=0,EVT_INIT_2ND=5,EVT_SHUTDOWN=7,EVT_SHUTDOWN_CANCEL=8,
   EVT_ALL_APP_READY=17,EVT_APP_READY_SYNC=18,EVT_APP_READY=19,EVT_CARD_MOUNT=24,
   SETUP_PAGE_ID=638,SETUP_DESCRIPTOR=0xa028d1a10,SETUP_HEADER=0x4317e310,
   SETUP_ROWS=0x4317e420,SETUP_EVENTS=0x4317ebe0,
   SETUP_STOCK_ROW_COUNT=45,SETUP_TEMPLATE_ROW_INDEX=42,
   SETUP_FIRST_TEXT_ID=651,SETUP_TEMPLATE_TEXT_ID=906,
   STOCK_TEXT_COUNT=3204,STOCK_LANGUAGE_COUNT=29,
   PAGE_ROOTS=0xa032d5de8,TEXT_COUNT_ADDR=0xa02822824,LOCALE_INDEX_ADDR=0,
   TEXT_POOL_ROOT=0xa02f4ab28,FONT_MAP_ROOT=0xa02f4ab30,
   TEXT_OFFSETS_ROOT=0xa02f4ab38,TEXT_ATTR_ROOT=0xa02f4ab40,
   MENU_NAV_TABLE=0x43014bb8,MENU_STAY_SELECTOR=0x6b8,MENU_BACK_SELECTOR=0x6b9,
   MENU_BACK_CALLBACK=0,MENU_NAVIGATE_GROUP=0x403adbac,
   GUI_MUTEX=0xa032dcb98,GUI_LOCK_FN=0x40d30004,GUI_UNLOCK_FN=0x40d2ffb0,
   GUI_CURRENT_PAGE=0x403d6d38,GUI_FIND_ROW=0x40325fac,GUI_ROW_CHILD=0x4031fa5c,
   GUI_MARK_DIRTY=0x403ec980,GUI_COMPOSITOR_SUBMIT=0x403eb0dc,GUI_COMPOSITOR_CTX=0x403eb078,
   GUI_VALUE_CHILD_ID=0x4bec,GUI_ARROW_CHILD_ID=0x4bed,GUI_TITLE_CHILD_ID=0x4bf1,
   GUI_ROW_STRIDE=0x140,GUI_VALUE_STRIDE=0x118,
   FONT_LOCK_FN=0x402e4364,FONT_UNLOCK_FN=0x402e4378,FONT_ENGINE_PTR=0xa02eac0e8,
   FONT_SELECT_FN=0x40884508,FONT_PREPARE_FN=0x40883a38,
   FONT_FALLBACK_DATA=0x42271338,FONT_FALLBACK_BYTES=170765,
   FONT_MEASURE_FN=0x4088f2a0,FONT_SET_LAYOUT_FN=0x4088ea2c,
   PTP_VERSION_CODE=533,
   USB_HELPER_0=0x4127d758,USB_HELPER_1=0x4127d818,USB_HELPER_2=0x4127d1f0,USB_HELPER_3=0x4127c7e8),
  zplugin=dict(vendor='Nikon',model='Z9',firmware=(5<<16)|33,region='nor-eg',region_id=1,
   base=0x160000,unit_bytes=0x20000,name='z9-fenestra-c533.zplugin',loader_name='z9-fenestra-c533-loader.zplugin'),
  ptp_identity=(('Z 9','Z9'),('5.33','V5.33')),
  card_boot_hooks=(0x408bb228,0x408c0674,0x408c0614),
  card_capacity=dict(
   chain=[(0x402dc99c,0x408b94f8),(0x408b9538,0x408bb1f8),(0x408bb248,0x408bcd54)],
   loop=0x408bcda4,error=0x408bb270),
  capture_provider=None,
  build=dict(
   builder='build_z9_core.py',candidate_file='z9-core.main',candidate_sha_key='candidate_sha256',
   elf_file='core.elf',bin_file='core.bin',
   debug_identity_header='z9_debug_identity.h',debug_identity_symbol='fx_z9_debug_build',
   supports_native_capture=False,supports_trace_hooks=False,
   capture_trampolines_module=None,card_port_attach='fx_z9_card_port_attach',
   record_identity=0x00090533,
   verify_mode='standard-core',
   core_hooks=dict(
    base={0x403d6618:'fx_z9_menu_page',0x4032e57c:'fx_z9_menu_text',
          0x40d65a98:'fx_z9_system_dispatch',0x403afa44:'fx_z9_menu_navigate'},
    ptp={0x407e2e0c:('fx_z9_ptp_lookup','fx_z9_ptp_original_lookup'),
         0x407e1834:('fx_z9_ptp_session','fx_z9_ptp_original_session'),
         0x4035705c:('fx_z9_ptp_operations','fx_z9_ptp_original_operations')},
    rtos=(0x40c05714,'fx_z9_rtos_printf','fx_z9_rtos_original_printf')),
   native_namespace=dict(root=0xa032d5de8,navigate=0x403afa44,apply=0x403adbac,prefix='fx_z9',
    image='z9-core.main',code='core.bin')),
  abi_evidence=['docs/porting.md','host/verify_platform_build.py','host/verify_native_namespace.py']),
 'z63-c201':dict(model='Nikon Z6III',version='C 2.01',bytes=88830367,
  nor_layout_offset=0x5464268,
  ddr_range=(0xa00000000,0xa40000000),
  sha256='d78e4d0358f550d9f3a3a9da3a8beee314a3b90de8bcc13117e029f7821cf252',
  module_identity='d78e4d0358f550d9f3a3a9da3a8beee314a3b90de8bcc13117e029f7821cf252',
  functions={'rtos.memory.allocate':0x40d32d00,'rtos.task.create':0x4018afb8,'rtos.task.resume':0x4018b53c,'rtos.task.delay':0x4018ddc8,
   'camera.card.open':0x402e61e0,'camera.card.read':0x402e63b0,'camera.card.close':0x402e6240,
   'camera.card.seek64':0x402e65d8,
   'camera.menu.page.get':0x403edb18,'camera.menu.text.get':0x40339f30,
   'camera.ui.editor.init':0x4063cc9c,'camera.ui.editor.read':0x4063f0b8,
   'camera.ui.editor.insert-byte':0x40640a1c,'camera.ui.editor.delete-byte':0x4063f230,'camera.ui.editor.hit':0x40640c68,
   'camera.ui.text.measure':0x4032a814,'camera.ui.text.align':0x404056b0,
   'camera.ui.bounds.get':0x4032a6fc,'camera.ui.bounds.set':0x4032a6a0,
   'camera.card.directory.open':0x402e695c,'camera.card.directory.next':0x402e6a0c,
   'camera.card.directory.close':0x402e6a5c,'camera.card.rename':0x402e66ec,'camera.card.write':0x402e6474,
   'rtos.memory.release':0x40d32d40,
   'rtos.mmu.map':0x40170194,'rtos.mmu.unmap':0x401701c8,'rtos.mmu.protect':0x40170138,
   'rtos.mmu.context.map':0x40174ccc,'rtos.mmu.context.unmap':0x401744c0,
   'rtos.mmu.context.protect':0x401752f4,'rtos.mmu.context.walk':0x40174744,
   'rtos.mmu.context.translate':0x401751dc,'rtos.mmu.context.attributes':0x40175248,
   'rtos.mmu.translate':0x40170498,'rtos.mmu.attributes':0x401706ac,'rtos.mmu.mapped':0x40170678,'rtos.mmu.invalidate':0x4017077c,
   'rtos.mmu.invalidate-all':0x401707c8,
   'rtos.irq.register':0x4016d97c,'rtos.irq.register-affinity':0x4016d99c,'rtos.irq.unregister':0x4016d9bc,
   'rtos.irq.disable':0x4016da34,'rtos.irq.enable':0x4016da4c,'rtos.irq.status':0x4016da64,
   'rtos.irq.priority-levels':0x4016dad4,'rtos.irq.limit':0x4016db04,
   'rtos.irq.priority.get':0x4016db1c,'rtos.irq.priority.set':0x4016db98,
   'rtos.irq.trigger.get':0x4016dbb8,'rtos.irq.trigger.set':0x4016dc20,
   'rtos.irq.pending.set':0x4016dcbc,'rtos.irq.pending.clear':0x4016dc70,'rtos.irq.pending.is-set':0x4016dd08,
   'rtos.irq.affinity.set':0x4016de38,'rtos.irq.affinity.get':0x4016de90,
   'rtos.mutex.create':0x40185064,'rtos.mutex.delete':0x40185250,
   'rtos.mutex.lock':0x401854ac,'rtos.mutex.try-lock':0x40185788,
   'rtos.mutex.lock-timeout':0x40185974,'rtos.mutex.unlock':0x40185d18,
   'rtos.spinlock.init':0x40176b50,'rtos.spinlock.try-lock':0x40176c18,'rtos.spinlock.unlock':0x40176cc0,
   'rtos.semaphore.create':0x40186594,'rtos.semaphore.delete':0x40186768,
   'rtos.semaphore.signal':0x40186924,'rtos.semaphore.signal-irq':0x40186b18,
   'rtos.semaphore.wait':0x40186cf8,'rtos.semaphore.poll':0x40186e8c,
   'rtos.semaphore.wait-timeout':0x40186fac,
   'rtos.context.is-irq':0x40189440,'rtos.event.create':0x4017fc44,'rtos.event.delete':0x4017fe08,
   'rtos.event.set':0x4017ffc4,'rtos.event.set-irq':0x40180184,
   'rtos.event.clear-keep':0x40180344,'rtos.event.clear-keep-irq':0x4018045c,'rtos.event.wait':0x401809e8},
  tables={'camera.ui.editor.template':(0xa029140d0,96),'rtos.irq.controller':(0xa04ed3b38,0x2338),'rtos.mmu.context':(0xa04edb048,0x58),'camera.menu.page-roots':(0xa03420d50,56),'camera.locale.font-root':(0xa0305f980,8),'camera.sensor.table-pointer':(0xa04ce57f0,8)},
  native_pages=dict(first=85523376,stop=0x712,kinds={2:1480,0:3,3:144,5:182}),
  port=dict(
   HEAP_ALLOCATE=0x40d32d00,HEAP_RELEASE=0x40d32d40,
   TASK_CREATE=0x4018afb8,TASK_RESUME=0x4018b53c,TASK_DELAY=0x4018ddc8,
   CARD_OPEN=0x402e61e0,CARD_READ=0x402e63b0,CARD_WRITE=0x402e6474,
   CARD_CLOSE=0x402e6240,CARD_UNLINK=0x402e673c,
   CARD_DIR_OPEN=0x402e695c,CARD_DIR_NEXT=0x402e6a0c,CARD_DIR_CLOSE=0x402e6a5c,
   EVT_CREATE_2ND=1,EVT_INIT_2ND=6,EVT_SHUTDOWN=8,EVT_SHUTDOWN_CANCEL=9,
   EVT_ALL_APP_READY=18,EVT_APP_READY_SYNC=19,EVT_APP_READY=20,EVT_CARD_MOUNT=25,
   SETUP_PAGE_ID=690,SETUP_DESCRIPTOR=0xa028d5590,SETUP_HEADER=0x43e2a5e0,
   SETUP_ROWS=0x43e2a6f0,SETUP_EVENTS=0x43e2af88,
   SETUP_STOCK_ROW_COUNT=50,SETUP_TEMPLATE_ROW_INDEX=47,
   SETUP_FIRST_TEXT_ID=651,SETUP_TEMPLATE_TEXT_ID=912,
   STOCK_TEXT_COUNT=3285,STOCK_LANGUAGE_COUNT=29,
   PAGE_ROOTS=0xa03420d50,TEXT_COUNT_ADDR=0xa02822854,LOCALE_INDEX_ADDR=0,
   TEXT_POOL_ROOT=0xa0305f978,FONT_MAP_ROOT=0xa0305f980,
   TEXT_OFFSETS_ROOT=0xa0305f988,TEXT_ATTR_ROOT=0xa0305f990,
   MENU_NAV_TABLE=0x43e5c558,MENU_STAY_SELECTOR=0x712,MENU_BACK_SELECTOR=0x713,
   MENU_BACK_CALLBACK=0,MENU_NAVIGATE_GROUP=0x403be714,
   GUI_MUTEX=0xa03427f40,GUI_LOCK_FN=0x40d328b8,GUI_UNLOCK_FN=0x40d32864,
   GUI_CURRENT_PAGE=0x403ee214,GUI_FIND_ROW=0x40331b28,GUI_ROW_CHILD=0x4032b8bc,
   GUI_MARK_DIRTY=0x40405478,GUI_COMPOSITOR_SUBMIT=0x40403ad0,GUI_COMPOSITOR_CTX=0x40403a6c,
   GUI_VALUE_CHILD_ID=0x4dc0,GUI_ARROW_CHILD_ID=0x4dc1,GUI_TITLE_CHILD_ID=0x4dc6,
   GUI_ROW_STRIDE=0x1c0,GUI_VALUE_STRIDE=0x118,
   FONT_LOCK_FN=0x402ee264,FONT_UNLOCK_FN=0x402ee278,FONT_ENGINE_PTR=0xa02fc0d68,
   FONT_SELECT_FN=0x408d0f30,FONT_PREPARE_FN=0x408d0460,
   FONT_FALLBACK_DATA=0x42e40d06,FONT_FALLBACK_BYTES=170765,
   FONT_MEASURE_FN=0x408dbcc8,FONT_SET_LAYOUT_FN=0x408db454,
   PTP_VERSION_CODE=201),
  zplugin=dict(vendor='Nikon',model='Z6III',firmware=(2<<16)|1,region='nor-eg',region_id=1,
   base=0x160000,unit_bytes=0x20000,name='z6iii-fenestra-c201.zplugin',loader_name='z6iii-fenestra-c201-loader.zplugin'),
  ptp_identity=(('Z 6_3','Z6_3','Z6III'),('2.01','V2.01')),
  card_boot_hooks=(0x40908e94,0x4090cbb4,0x4090cb54),
  card_capacity=dict(
   chain=[(0x402e6ae8,0x40908df8),(0x40908e1c,0x40908e7c),(0x40908eb4,0x40909220)],
   loop=0x40909270,error=0x40908edc),
  capture_provider=None,
  build=dict(
   builder='build_z63_core.py',candidate_file='z63-core.main',candidate_sha_key='candidate_sha256',
   elf_file='core.elf',bin_file='core.bin',
   debug_identity_header='z63_debug_identity.h',debug_identity_symbol='fx_z63_debug_build',
   supports_native_capture=False,supports_trace_hooks=False,
   capture_trampolines_module=None,card_port_attach='fx_z63_card_port_attach',
   record_identity=630201,
   verify_mode='standard-core',
   core_hooks=dict(
    base={0x403edb18:'fx_z63_menu_page',0x40339f30:'fx_z63_menu_text',
          0x40d66ef0:'fx_z63_system_dispatch',0x403c0464:'fx_z63_menu_navigate'},
    ptp={0x40830ce4:('fx_z63_ptp_lookup','fx_z63_ptp_original_lookup'),
         0x4082f8dc:('fx_z63_ptp_session','fx_z63_ptp_original_session'),
         0x40363bb4:('fx_z63_ptp_operations','fx_z63_ptp_original_operations')},
    rtos=(0x40c05344,'fx_z63_rtos_printf','fx_z63_rtos_original_printf')),
   native_namespace=dict(root=0xa03420d50,navigate=0x403c0464,apply=0x403be714,prefix='fx_z63',
    image='z63-core.main',code='core.bin')),
  abi_evidence=['docs/porting.md','host/verify_platform_build.py','host/verify_native_namespace.py'])}

REQUIRED_BUILD_DESCRIPTOR_KEYS=(
 'builder','candidate_file','candidate_sha_key','elf_file','bin_file',
 'debug_identity_header','debug_identity_symbol','supports_native_capture',
 'supports_trace_hooks','capture_trampolines_module','card_port_attach',
 'verify_mode','native_namespace')

def target_build_descriptor(target:str)->dict:
    if target not in PROFILES or 'build' not in PROFILES[target]:
        raise ValueError(f'missing build descriptor for target {target!r}')
    desc=PROFILES[target]['build']
    missing=[k for k in REQUIRED_BUILD_DESCRIPTOR_KEYS if k not in desc]
    if missing:
        raise ValueError(f'incomplete build descriptor for {target!r}: {missing}')
    return desc

def validate_target_descriptors(profiles=None)->dict:
    """Validate that every registered profile declares a complete BUILD-10 target descriptor."""
    table=PROFILES if profiles is None else profiles
    validate_unique_firmware_tags(table)
    out={}
    for name,cfg in sorted(table.items()):
        desc=cfg.get('build')
        if not isinstance(desc,dict):
            raise ValueError(f'target {name!r} missing build descriptor')
        missing=[k for k in REQUIRED_BUILD_DESCRIPTOR_KEYS if k not in desc]
        if missing:
            raise ValueError(f'target {name!r} build descriptor missing keys: {missing}')
        if desc['verify_mode']=='standard-core' and 'core_hooks' not in desc:
            raise ValueError(f'standard-core target {name!r} missing core_hooks')
        if 'card_boot_hooks' not in cfg or len(cfg['card_boot_hooks'])!=3:
            raise ValueError(f'target {name!r} missing 3-tuple card_boot_hooks')
        if 'card_capacity' not in cfg:
            raise ValueError(f'target {name!r} missing card_capacity')
        if 'ptp_identity' not in cfg:
            raise ValueError(f'target {name!r} missing ptp_identity')
        if desc['verify_mode']=='standard-core' and not desc.get('core_hooks'):
            raise ValueError(f'target {name!r} standard-core verify_mode requires non-empty core_hooks')
        ns=desc['native_namespace']
        for nk in ('root','navigate','apply','prefix','image','code'):
            if nk not in ns:
                raise ValueError(f'target {name!r} native_namespace missing {nk!r}')
        out[name]=desc
    return out

# Independently observed original dispatcher ABI. These are mid-function
# instruction windows, never exported as callable named bindings. The source
# page is x20; selected 32-byte event is x22; x0 is NOT a page argument.
UI_CONDITION_ABI = {'zr-c110': (1079156136, 168, 'd268b51081f7f0a1103a87522470a16cc7601cdcdda0dbbcd35dfcfa5792f4bc'), 'zr-c200': (0x4052a8ac, 168, 'd8543d7c75088eb2c2b61bf20a80c359906a593ef15fd53710a929340f9dc41b'), 'z9-c532': (1078993640, 168, '8731d7c78c916f02977eaaf3f9327f3f1484df5f58adc81465938dccc4f7a3c8'), 'z9-c533': (1078993640, 168, '8731d7c78c916f02977eaaf3f9327f3f1484df5f58adc81465938dccc4f7a3c8'), 'z63-c201': (0x4052ad38, 168, '89d45641034ffe76d420df6ca4f0dc28ca33d4c5da77f8dcacc4a21fb774b3d8')}

def verify_ui_condition_abi(target,data):
    if target not in UI_CONDITION_ABI:raise ValueError('unknown native condition ABI')
    address,size,digest=UI_CONDITION_ABI[target];at=address-BASE;original=data[at:at+size];expected=original.hex()
    if len(original)!=size or hashlib.sha256(original).hexdigest()!=digest:raise ValueError('native condition caller ABI differs')
    return dict(schema='fenestra.native-condition/v1',source_page='x20',selected_event='x22',
                ordinary_arguments=False,dispatcher_window=hex(address),original=expected,
                condition_call=hex(address+0xa4),return_address=hex(address+0xa8),
                evidence='docs/porting.md')

def compute_namespace_base(stop_selector):
    """Dynamic collision-free Fenestra page namespace base (SL-32).

    Preserves 0x7000 for cameras whose stock stop < 0x7000, and shifts upward
    on 0x100 alignment for future cameras with larger stock page tables.
    """
    aligned=(int(stop_selector)+0x1ff)&~0xff
    return aligned if aligned>0x7000 else 0x7000

def verify_page_namespace(profile,data):
    """Check the full fixed native array, including gaps, dialogs and live view.

    The stop selector is independently bound by each original navigator. It is
    NOT the first gap or the end of the consecutive kind-2 menu prefix.
    """
    layout=profile['native_pages'];counts={};gaps=[]
    base=int(profile.get('namespace_base') or compute_namespace_base(layout['stop']))
    if not 0<layout['stop']<base or base+0x2500>0xffff:raise ValueError('native page range overlaps extensions')
    for page in range(1,layout['stop']):
        identity=struct.unpack_from('<I',data,layout['first']+(page-1)*96)[0]
        kind=identity&65535;counts[kind]=counts.get(kind,0)+1
        if not identity:gaps.append(page)
        elif identity>>16!=page or kind not in (2,3,5):raise ValueError('native page array differs')
    if counts!=layout['kinds']:raise ValueError('native page kinds/counts differ')
    delta=base-0x7000
    return dict(first_file=layout['first'],native_slots=layout['stop']-1,kinds=counts,gaps=gaps,
                fenestra=base,wonderlantern=base+1,module_base=0x7100+delta,module_limit=0x9500+delta,
                manager_base=0x704a+delta,startup_auto=0x705c+delta,extension_limit=0x9500+delta,collision_free=True)

def verify_card_capacity(target,data):
    """Independent original call chain and FCB bound, not a runtime free count."""
    cfg=PROFILES.get(target,{}).get('card_capacity')
    if not cfg:raise ValueError('unverified native card capacity profile')
    chain,loop,error=cfg['chain'],cfg['loop'],cfg['error']
    for address,destination in chain:
        word=struct.unpack_from('<I',data,address-BASE)[0]
        displacement=word&0x03ffffff
        if displacement&(1<<25):displacement-=1<<26
        if word>>26!=0x25 or address+4*displacement!=destination:
            raise ValueError('original file allocation chain differs')
    # CMP X21,#30 / B.LO (or B.NE) loop; MOV W21,#0x901 / MOVK W21,#0x8000,LSL#16.
    if struct.unpack_from('<II',data,loop-BASE) not in ((0xf1007abf,0x54ffff43),(0xf1007abf,0x54ffff41)):raise ValueError('original FCB limit differs')
    if struct.unpack_from('<II',data,error-BASE)!=(0x52812035,0x72b00015):raise ValueError('original FCB exhaustion code differs')
    return dict(name='camera.card.streams.a',limit=30,exhausted='0x80000901',
        call_chain=[dict(call=hex(a),target=hex(b)) for a,b in chain],loop=hex(loop),error=hex(error),
        coverage='partial; original callers and raw native calls untracked',free_capacity_known=False)

def read_stock_application(profile,firmware):
    """Read an installed EG/MAIN image, a 64/128/256 MiB P0 NOR dump, or an EG+CRC16 member."""
    path=Path(firmware)
    size=path.stat().st_size
    expected_len=profile['bytes']
    chip_base=profile.get('zplugin',{}).get('base',BASE-0x40000000)
    with path.open('rb') as f:
        if size in (0x4000000,0x8000000,0x10000000) and chip_base+expected_len<=size:
            f.seek(chip_base)
            data=f.read(expected_len)
        elif size==expected_len:
            data=f.read(expected_len)
        elif size==expected_len+2:
            from binascii import crc_hqx
            data=f.read(expected_len)
            tail=f.read(2)
            if len(tail)!=2 or crc_hqx(tail,crc_hqx(data,0))!=0:
                raise ValueError('application CRC16 member check failed')
        else:
            raise ValueError('wrong original application length')
    if len(data)!=expected_len:raise ValueError('wrong original application length')
    return data

def load(target,firmware):
    if target not in PROFILES:raise ValueError('unknown platform profile')
    p=PROFILES[target]
    data=read_stock_application(p,firmware)
    if hashlib.sha256(data).hexdigest()!=p['sha256']:raise ValueError('wrong original firmware identity')
    verify_page_namespace(p,data)
    verify_ui_condition_abi(target,data)
    verify_card_capacity(target,data)
    return p,data

def generate(target,firmware,output,overwrite=False):
    from file_io import prepare_output_dir
    from inspect_nor_layout import decode_layout
    from inspect_nor_access import verify_nor_access
    from inspect_nor_resource import verify_nor_resource
    from inspect_nor_cpu import verify_nor_cpu
    p,data=load(target,firmware)
    out=prepare_output_dir(output,root=ROOT,overwrite=overwrite,create=True)
    records=[];lines=['/* Generated from a complete pinned original image. */',
                     'static const FxNamedBinding fx_target_bindings[]={']
    nor=decode_layout(data,p['nor_layout_offset'],BASE)
    nor_access=verify_nor_access(target,data)
    nor_resource=verify_nor_resource(target,data)
    nor_cpu=verify_nor_cpu(target,data)
    origin=nor[0]['mapped_start'];length=nor[-1]['mapped_end']-origin
    [solid_end]=[row['mapped_end'] for row in nor if row['name']=='SOLID']
    lines.insert(1, '#include "fenestra_nor_sdk.h"\n'
        'static const FxNorNative fx_target_nor={.window={'
        f'{{UINT64_C({origin}),UINT64_C({origin}),0u,UINT64_C({length})}},'
        '{(void *)&fx_target_nor.guard,fx_nor_guarded_words}},.guard={'
        f'(const volatile int32_t *)UINT64_C({nor_access["request_mutex"]}),'
        f'(int32_t (*)(int32_t))UINT64_C({nor_access["try_lock"]}),'
        f'(int32_t (*)(int32_t))UINT64_C({nor_access["unlock"]}),'
        '{NULL,fx_native_nor_read_words}}};\n'
        'static const FxNorApi fx_target_nor_api={\n'
        '    .abi=1u,.bytes=sizeof(FxNorApi),.region=fx_overlay_ranges_region,\n'
        '    .ranges_init=fx_overlay_ranges_init_io,.ranges_verify=fx_overlay_ranges_verify_io,\n'
        '    .window_read=fx_nor_window_read,.view_init=fx_nor_view_init,\n'
        '    .view_read=fx_nor_view_read,.view_apply=fx_nor_view_apply,.store_init=fx_nor_store_init,\n'
        '    .publish=fx_nor_store_publish,.open=fx_nor_store_open,.read=fx_nor_lease_read,\n'
        '    .apply=fx_nor_lease_apply,.close=fx_nor_store_close,.collect=fx_nor_store_collect,\n'
        '    .image_begin=fx_nor_image_begin,.image_step=fx_nor_image_step,.image_borrow=fx_nor_image_borrow,\n'
        '    .image_cancel=fx_nor_image_cancel,.image_finish=fx_nor_image_finish\n};\n'
        'static FxResult fx_target_nor_resource(void *context,uint32_t op,const FxNamedBinding *binding,'
        'FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,const FxServiceRequest *q,FxServiceReply *a) {\n'
        '    (void)context;return fx_native_nor_resource(&fx_target_nor,op,binding,owner,token,cookie,q,a);\n}')
    lines.append('{"camera.nor",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING,0,(uintptr_t)fx_target_nor_resource,{0}},')
    records.append(dict(name='camera.nor',kind='device',abi='device',version=1,native_provider=True,
                        origin='src/native_nor.c:fx_native_nor_resource',read_only=True))
    lines.append('{"camera.nor.window",FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,'
                 'sizeof(FxNorWindow),(uintptr_t)&fx_target_nor.window,{0}},')
    records.append(dict(name='camera.nor.window',kind='table',abi='native-FxNorWindow',version=1,
                        bytes=48,native_provider=True,read_only=True,lifetime='Port; retained through reboot'))
    lines.append('{"camera.nor.api",FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,'
                 'sizeof(FxNorApi),(uintptr_t)&fx_target_nor_api,{0}},')
    records.append(dict(name='camera.nor.api',kind='table',abi='native-FxNorApi',version=1,
                        bytes=160,native_provider=True,read_only=True,lifetime='Core; retained through reboot'))
    # Card Ports install the independently checked getter, copier, and XIP routes.
    # Legacy monolithic builds do not advertise a device whose routes are absent.
    latched_entries=','.join(f'{{{row["resource"]}u,0u,(uintptr_t)UINT64_C({row["slot"]:#x})}}'
                             for row in nor_resource['latched_slots'])
    lines.insert(2, '#ifdef FX_CARD_NOR_REDIRECT\n#include "fenestra_nor_redirect_port.h"\n'
        '#include "fenestra_nor_cpu_native.h"\n'
        'extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile;\n'
        f'static const FxNorLatchedSlot fx_target_nor_latched_slots[]={{{latched_entries}}};\n'
        'static const FxNorRedirectPort fx_target_nor_redirect={&fx_target_nor.window,'
        f'(uint32_t (*)(uint32_t,FxNorResourceInfo *))UINT64_C({nor_resource["describe"]}),'
        f'{nor_resource["limit"]}u,'
        f'fx_native_nor_cpu_make_port,&fx_card_nor_cpu_profile,'
        f'UINT64_C({nor_cpu["code_begin"]}),UINT64_C({solid_end}),'
        f'fx_target_nor_latched_slots,{len(nor_resource["latched_slots"])}u,'
        f'fx_native_nor_bulk_read,&fx_target_nor}};\n'
        'static FxResult fx_target_nor_redirect_resource(void *context,uint32_t op,const FxNamedBinding *binding,'
        'FxPlatformOwner *owner,uint64_t token,uint64_t *cookie,const FxServiceRequest *q,FxServiceReply *a) {\n'
        '    (void)context;(void)binding;return fx_native_nor_redirect_resource(&fx_target_nor_redirect,op,owner,token,cookie,q,a);\n}'
        '\n#endif')
    lines+=['#ifdef FX_CARD_NOR_REDIRECT',
        '{"camera.nor.redirect",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING|FX_SDK_NATIVE,0,(uintptr_t)fx_target_nor_redirect_resource,{0}},',
        '#endif']
    records.append(dict(name='camera.nor.redirect',kind='device',abi='device',version=1,
        native_provider=True,conditional='FX_CARD_NOR_REDIRECT',origin='src/nor_redirect.c',
        scope='unified rootless global SOLID + SNOR_USER NOR substitution (CPU XIP, DMA copy_submit, resource cache + latched pointers, external .nor)'))
    lines.insert(1, '#include "platform_port_profile.h"\n#include "fenestra_port_card_shim.h"')
    for name,address in p['functions'].items():
        at=address-BASE;original=data[at:at+16]
        if at<0 or len(original)!=16 or not any(original):raise ValueError('missing native function '+name)
        records.append(dict(name=name,kind='function',abi='aapcs64-u64x8',address=hex(address),original=original.hex(),version=1))
        lines.append('{'+json.dumps(name)+',FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,'+
                     hex(address)+'ull,{'+','.join(map(str,original))+'}},')
    for name,(address,size) in p['tables'].items():
        records.append(dict(name=name,kind='table',abi='bytes',address=hex(address),bytes=size,version=1,
                            original=None,note='original keyboard page; geometry only, business callbacks must be replaced' if name=='camera.ui.editor.template' else 'original native correction records' if name=='camera.video.correction.records' else 'BSS pointer storage; populated by original initialization'))
        lines.append('{'+json.dumps(name)+',FX_BIND_TABLE,FX_CALL_BYTES,1,FX_BIND_READ|FX_BIND_ESCAPE,FX_SDK_BINDING|FX_SDK_NATIVE,'+
                     str(size)+','+hex(address)+'ull,{0}},')
    lines.insert(1,'#include "fenestra_native_editor.h"')
    lines.append('{"camera.ui.editor.page.build",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_editor_build,{0}},')
    records.append(dict(name='camera.ui.editor.page.build',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/native_editor.c:fx_native_editor_build',original=None))
    lines.insert(1,'extern int64_t fx_native_irq_mailbox(uintptr_t,uintptr_t);')
    lines.append('{"rtos.irq.mailbox",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_irq_mailbox,{0}},')
    records.append(dict(name='rtos.irq.mailbox',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/native_res_events.c:fx_native_irq_mailbox',original=None))
    lines.insert(1,'extern int64_t fx_native_event_signal(uintptr_t,uint32_t);')
    lines.append('{"rtos.event.signal",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_event_signal,{0}},')
    records.append(dict(name='rtos.event.signal',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/native_res_events.c:fx_native_event_signal',original=None))
    lines.append('{"core.context",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_context,{0}},')
    records.append(dict(name='core.context',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/platform_native.c:fx_native_context',original=None))
    lines.append('{"core.translation",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_translation,{0}},')
    records.append(dict(name='core.translation',kind='function',abi='aapcs64-u64x8',version=1,native_builtin=True,
                        origin='src/platform_native.c:fx_native_translation',original=None))
    for name in ('core.providers','core.streams','core.logs','core.time','core.self'):
        lines.append('{"%s",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_BINDING,0,(uintptr_t)fx_extensions_resource,{0}},'%name)
        records.append(dict(name=name,kind='device',abi='device',version=1,native_provider=True))
    for name,kind,abi,cap in [('core.schedule','DEVICE','DEVICE','QUERY'),('core.critical','DEVICE','DEVICE','NATIVE'),('rtos.mappings','DEVICE','DEVICE','NATIVE'),('rtos.events','DEVICE','DEVICE','NATIVE'),('core.machine','DEVICE','DEVICE','NATIVE'),('core.memory','DEVICE','DEVICE','MEMORY'),('card.files','DEVICE','DEVICE','FILES'),('core.hooks','HOOK','EVENTS','NATIVE'),('core.tick','HOOK','EVENTS','QUERY'),('core.services','DEVICE','DEVICE','BINDING')]:
        records.append(dict(name=name,kind=kind.lower(),abi=abi.lower(),version=1,native_provider=True))
        lines.append('{'+json.dumps(name)+',FX_BIND_'+kind+',FX_CALL_'+abi+',1,0,FX_SDK_'+cap+',0,1,{0}},')
    lines.insert(1,'extern FxResult fx_account_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);')
    lines.append('{"core.resources",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_QUERY,0,(uintptr_t)fx_account_resource,{0}},')
    records.append(dict(name='core.resources',kind='device',abi='device',version=1,native_provider=True,
                        origin='src/accounting.c:fx_account_resource'))
    lines.insert(1,'extern FxResult fx_capacity_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);')
    lines.append('{"core.capacity",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_QUERY,0,(uintptr_t)fx_capacity_resource,{0}},')
    records.append(dict(name='core.capacity',kind='device',abi='device',version=1,native_provider=True,
                        origin='src/capacity.c:fx_capacity_resource'))
    cap_prov=p.get('capture_provider')
    if cap_prov:
        # The generic registry routes model providers by the checked profile's
        # callback pointer, not a camera-specific branch in common services.
        cond=cap_prov['conditional'];sym=cap_prov['symbol']
        lines+=[f'#ifdef {cond}',
                f'{{{json.dumps(cap_prov["name"])},FX_BIND_DEVICE,FX_CALL_DEVICE,{cap_prov["version"]},FX_BIND_PROVIDER,FX_SDK_BINDING,0,(uintptr_t){sym},{{0}}}},',
                '#endif']
        lines.insert(1,f'#ifdef {cond}\nextern FxResult {sym}(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);\n#endif')
        records.append(dict(name=cap_prov['name'],kind='device',abi='device',version=cap_prov['version'],
                            native_provider=True,conditional=cond))
    lines+=['#ifdef FX_NATIVE_SCENE',
            '{"camera.display.scene",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_MENU,0,(uintptr_t)fx_native_scene_resource,{0}},',
            '#endif']
    lines.insert(1,'#ifdef FX_NATIVE_SCENE\nextern FxResult fx_native_scene_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);\n#endif')
    records.append(dict(name='camera.display.scene',kind='device',abi='device',version=1,
                        native_provider=True,conditional='FX_NATIVE_SCENE'))
    lines.insert(1,'#ifdef FX_NATIVE_UI_INPUT\nextern FxResult fx_native_ui_text_input(uint32_t,const char *,uint32_t);\n#endif')
    lines+=['#ifdef FX_NATIVE_UI_INPUT',
            '{"camera.ui.input.text",FX_BIND_FUNCTION,FX_CALL_U64_8,1,FX_BIND_ESCAPE,FX_SDK_NATIVE,0,(uintptr_t)fx_native_ui_text_input,{0}},',
            '#endif']
    records.append(dict(name='camera.ui.input.text',kind='function',abi='aapcs64-u64x8',version=1,
                        native_builtin=True,conditional='FX_NATIVE_UI_INPUT',
                        origin='src/native_ui_callbacks.c:fx_native_ui_text_input',original=None))
    lines.insert(1,'#ifdef FX_NATIVE_UI_INPUT\nextern FxResult fx_ui_document_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);\n#endif')
    lines+=['#ifdef FX_NATIVE_UI_INPUT',
            '{"core.ui.document",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_MENU,0,(uintptr_t)fx_ui_document_resource,{0}},',
            '#endif']
    records.append(dict(name='core.ui.document',kind='device',abi='device',version=1,
                        native_provider=True,conditional='FX_NATIVE_UI_INPUT',
                        origin='src/ui_document.c:fx_ui_document_resource'))
    lines+=['#ifdef FX_NATIVE_TASKS',
            '{"core.tasks",FX_BIND_DEVICE,FX_CALL_DEVICE,1,FX_BIND_PROVIDER,FX_SDK_NATIVE,0,(uintptr_t)fx_native_tasks_resource,{0}},',
            '#endif']
    lines.insert(1,'#ifdef FX_NATIVE_TASKS\nextern FxResult fx_native_tasks_resource(void *,uint32_t,const FxNamedBinding *,FxPlatformOwner *,uint64_t,uint64_t *,const FxServiceRequest *,FxServiceReply *);\n#endif')
    records.append(dict(name='core.tasks',kind='device',abi='device',version=1,
                        native_provider=True,conditional='FX_NATIVE_TASKS'))
    tag=firmware_tag(p['sha256'])
    boot_drive=p.get('boot_drive','A')
    ddr_min,ddr_max=p.get('ddr_range',(0xa00000000,0xa40000000))
    rec_id=p.get('build',{}).get('record_identity')
    if rec_id is None:
        rec_id=int(p['sha256'][:8],16)
    lines+=['};', '#define FX_TARGET_IDENTITY {'+','.join(map(str,bytes.fromhex(p['sha256'])))+'}',
            '#define FX_TARGET_MODULE_IDENTITY {'+','.join(map(str,bytes.fromhex(p['module_identity'])))+'}',
            '#define FX_TARGET_MODEL '+json.dumps(p['model']), '#define FX_TARGET_VERSION '+json.dumps(p['version']),
            '#define FX_TARGET_TAG '+json.dumps(tag),
        '#define FX_TARGET_MODEL '+json.dumps(p['model']),
        '#define FX_TARGET_VERSION '+json.dumps(p['version']),
        '#define FX_PORT_TARGET_IDENTITY {'+','.join(map(str,bytes.fromhex(p['module_identity'])))+'}',
            f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
            f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
            f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
            f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
            f'#define FX_TARGET_BOOT_FLAG_PATH "{boot_drive}:\\\\FENESTRA\\\\B_{tag}.FLG"',
            f'#define FX_TARGET_STARTUP_SLOT0_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.0"',
            f'#define FX_TARGET_STARTUP_SLOT1_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.1"',
            '#define FX_TARGET_CARD_STREAM_LIMIT 30u','#define FX_TARGET_CARD_STREAM_EXHAUSTED UINT32_C(0x80000901)']
    (out/'platform_bindings.h').write_text('\n'.join(lines)+'\n')
    port_header=[
        '/* Generated per-target Port constants from a complete pinned original image. */',
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_TARGET_TAG '+json.dumps(tag),
        '#define FX_TARGET_MODEL '+json.dumps(p['model']),
        '#define FX_TARGET_VERSION '+json.dumps(p['version']),
        '#define FX_PORT_TARGET_IDENTITY {'+','.join(map(str,bytes.fromhex(p['module_identity'])))+'}',
        f"#define FX_TARGET_BOOT_DRIVE '{boot_drive}'",
        f'#define FX_TARGET_RECORD_IDENTITY UINT32_C({rec_id:#x})',
        f'#define FX_PORT_DDR_MIN UINT64_C({ddr_min:#x})',
        f'#define FX_PORT_DDR_MAX UINT64_C({ddr_max:#x})',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/{boot_filename(p["sha256"])}"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/{port_target_tag(target,p["sha256"])}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "{boot_drive}:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "{boot_drive}:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({p["functions"]["camera.card.rename"]:#x})',
    ]
    for k,v in sorted(p.get('port',{}).items()):
        if v>=0x40000000:
            port_header.append(f'#define FX_PORT_{k} UINT64_C({v:#x})')
        else:
            port_header.append(f'#define FX_PORT_{k} {v}u')
    port_header.append('#endif')
    (out/'platform_port_profile.h').write_text('\n'.join(port_header)+'\n')
    result=dict(schema='fenestra.named-platform/v1',target=target,model=p['model'],version=p['version'],
                firmware_tag=tag,
                application_sha256=p['sha256'],module_identity=p['module_identity'],bindings=records,
                abi_evidence=p['abi_evidence'],native_namespace=verify_page_namespace(p,data),
                native_condition_abi=verify_ui_condition_abi(target,data),
                native_card_capacity=verify_card_capacity(target,data),
                native_nor_layout=nor,
                native_nor_access=nor_access,
                native_nor_resource=nor_resource,
                native_nor_cpu=nor_cpu,
                runtime_hooks_and_devices_qualified=False,
                registered_native_providers=['core.schedule','core.resources','core.capacity','rtos.mappings','rtos.events','core.machine','core.memory','card.files','core.hooks','core.tick','core.services','camera.nor'])
    (out/'bindings.json').write_text(json.dumps(result,indent=2)+'\n')
    return result
