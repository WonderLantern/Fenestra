# Platform porting guide

## Target definition and prerequisites

A port targets an exact camera model, firmware revision, and original application SHA-256. The five supported EXPEED 7 profiles (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`) share one byte-identical universal Core (`BOOT.BIN`), while each firmware has independently verified startup events, menu namespaces, function ABIs, Safe Format / `DataService` NVM Guard / NOR specs, and MMU/task interfaces. Never copy raw addresses between sibling bodies or minor firmware updates (see [Engineering lessons and permanent invariants](engineering-lessons.md)).

Prepare the unencrypted stock `MAIN`/`EG` application image (or `128 MiB` `P0` SPI NOR dump via AnyZCam), its full SHA-256 digest, LLVM (`clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm`, `llvm-size`), and a target test environment. Keep firmware dumps, disassembly, and vendor tables strictly in local gitignored `inputs/` directories.

## Architectural boundary rules (Loader / Core / Thin Port)

Respect the hard binary layer boundaries enforced by `host/verify_architecture_boundaries.py` and `host/verify_frozen_loader.py`:

- **Frozen Card Loader (`card-loader`, `src/card_boot_{entry,native}.c`, `src/card_payload.c`, `src/memory.c`, `host/build_card_loader.py`)**: per-target `<= 8,192 B` binary (`0x401fd000..0x401ff000`, currently `8,048 B` synthetic / `8,136–8,144 B` across all 5 stock ROMs with `48–56 B` headroom, `data_bss = 0`, `simd_fp = 0`; control page at `0x401ff000..0x40200000`). Preserves slot 0 (`boot_drive`) exclusive boot, `READ_CHUNK = 512 KiB`, runtime-probed GPR-only AArch64 `crc32x`/`crc32b`, `BARRIER_POLL_MS = 2`, `FNB3+FPI1` PIE DDR loading (`<= 16 MiB`, `R_AARCH64_RELATIVE`, W^X `protect_rx`), `FxCardPayloadBoot` v3 (`144 B`, `loader_abi = 3`, `loader_flags = 0x7f`), `COMMITTING`/`ABORT`/`COMMIT_UNCERTAIN` linearization, and `10 s` idle / `30 s` hard progress-lease timeouts.
- **Universal PIE Core (`card-core`, `128` TUs in `CORE_SHARED_SOURCES`, `0` `PORT_COMMON_SOURCES`, `BOOT.BIN`)**: camera-agnostic and byte-identical across all EXPEED 7 targets. Never add `#ifdef` model branches, camera-specific addresses, or single-body capture/trace hooks to Core. All shared runtime updates ship as a single `BOOT.BIN` drop-in with zero Port rebuilds under `FxCorePort v4` (`"FXPORT-ABI-v4:"`).
- **Thin Pure-Data Port (`card-port`, `targets/<target>.json` + `src/platform/<target>/`)**: strictly **`<= 24 KiB`**, **`<= 25` Core IAT imports**, **`0` Core runtime C functions compiled into the Port ELF** (all 5 current EXPEED 7 thin Ports measure `21,308–21,328 B`, `22` imports, `52` routes, `1,248 B` veneer island). Every Port must supply a unique `FxPortBoardProfile.record_identity` so shared multi-camera cards isolate startup journals cleanly.

## 1. Author a declarative target profile (`targets/<target>.json`)

All target profiles are declarative JSON documents under `targets/<target>.json`, loaded dynamically by `host/profile_registry.py` (`host/platform_profiles.py` is a thin compatibility façade; shared builders and verifiers resolve targets from the registry with zero target `if/elif` chains).

First run the structural locator against the unencrypted stock `MAIN`/`EG` image (or `64/128/256 MiB` `P0` SPI NOR dump or `EG+CRC16` image) to bootstrap candidate offsets:

```sh
python fenestra.py locate-profile --firmware inputs/new-main.bin --output build/located-profile.json
```

Pass `--compare-target zr-c110`, `--compare-target zr-c200`, `--compare-target z9-c532`, `--compare-target z9-c533`, or `--compare-target z63-c201` to cross-check against an existing firmware. Then create `targets/<target>.json` specifying:

- **Identity & metadata**: `schema` (`"fenestra.target-profile/v1"`), `target` (must match filename stem), `family`, `order`, `default`, `model`, `version`, `bytes`, full `sha256` (unique 24-bit `<TAG6>` verified by `validate_unique_firmware_tags()`), `module_identity` (`= sha256` for all new targets), optional `require_legacy_c110_pin`, optional `boot_drive` (slot 0 exclusive, default `'A'`), optional `ddr_range`, and optional attribution overrides (`port_version`, `port_author`, `port_copyright`).
- **Deliverable & descriptor fields**: `zplugin` (`vendor`, `model`, `firmware`, `region`, `region_id`, `base`, `unit_bytes`, `name`, `loader_name`), `build`, `builder_spec`, `ptp_identity`, `card_boot_hooks`, `card_capacity`, `port` constants (emitted automatically into generated `bindings/platform_port_profile.h`).
- **Hardware protection & NOR tables**: `card_format` (`format_site`, `format_mbr_site`, `mkdir`, `rmdir`, `setattr`, `media_dirs`, preimages), `nvm_guard` (5 NVM hooks, block table VA/count, guarded `block_ids`, preimages), `nor_layout_offset`, `nor_access`, `nor_resource`, `nor_cpu`, `functions` (native named bindings — e.g. `86` on ZR, `85` on Z9, `80` on Z6III), `tables`, `native_pages`, `displaced_sites`, `font_sites`, `ui_dispatch_sites`, `ui_condition_abi`, `abi_evidence`, and optional `observation` / legacy `c110_*` descriptors.

### Complete `targets/<target>.json` Schema Reference (37 Keys + Optional Overrides)

| Top-Level Key | Type | Required | Purpose & Subkeys |
| --- | --- | --- | --- |
| `schema` | `str` | Yes | Must be `"fenestra.target-profile/v1"` (`host/profile_registry.py`) |
| `target` | `str` | Yes | Canonical target identifier; must match `targets/<target>.json` filename stem |
| `family` | `str` | No | Camera platform family identifier (e.g. `"zr"`, `"z9"`, `"z63"`) |
| `order` | `int` | No | Deterministic registry sort priority (default `1000`) |
| `default` | `bool` | No | Marks the default CLI target profile (`true` on `zr-c110`) |
| `model` | `str` | Yes | Human-readable camera model string (`"Nikon ZR"`, `"Nikon Z 9"`, `"Nikon Z 6_3"`) |
| `version` | `str` | Yes | Stock firmware version string (`"C 1.10"`, `"C 2.00"`, `"C 5.32"`, `"C 5.33"`, `"C 2.01"`) |
| `bytes` | `int` | Yes | Exact unencrypted stock `MAIN`/`EG` image byte length |
| `nor_layout_offset` | `str` | Yes | Hex offset of the stock NOR partition table inside `MAIN`/`EG` (`0x53b3280` `zr-c110`, `0x5491ce0` `zr-c200`, `0x4db9d80` `z9-c532`/`z9-c533`, `0x5464268` `z63-c201`; distinct from `zplugin.base = 0x160000`) |
| `sha256` | `str` | Yes | 64-hex SHA-256 of the stock `MAIN`/`EG` image (top 6 hex chars form unique `<TAG6>`) |
| `module_identity` | `str` | Yes | 64-hex `.wlm` identity (`= sha256` on new targets; legacy pin on `zr-c110`) |
| `ddr_range` | `list\|null` | No | Optional `[min, max]` physical cached DDR bounds (defaults to `[0xa00000000, 0xa40000000)`; explicit on `z63-c201`) |
| `require_legacy_c110_pin` | `bool\|null` | No | Enforces legacy `zr-c110` module-identity pin compatibility check |
| `functions` | `dict` | Yes | Named native EL1 function VA bindings (`camera.card.*`, `camera.menu.*`, `camera.ui.*`, `camera.sensor.*`, `native.string.length`, `rtos.*`) |
| `tables` | `dict` | Yes | Named `(va, size)` firmware tables (`camera.locale.font-root`, `camera.menu.page-roots`, `camera.sensor.table-pointer`, `camera.ui.editor.template`, `camera.video.correction.records`, `rtos.irq.controller`, `rtos.mmu.context`) |
| `native_pages` | `dict` | Yes | Stock Setup/menu page bounds: `first`, `stop`, `kinds` |
| `port` | `dict` | Yes | Per-target ROM address/ID macros (`68` keys on ZR/Z6III, `72` keys on Z9) emitted to `bindings/platform_port_profile.h` (`CARD_*`, `EVT_*`, `FONT_*`, `GUI_*`, `HEAP_*`, `MENU_*`, `PAGE_ROOTS`, `PTP_VERSION_CODE`, `SETUP_*`, `STOCK_*`, `TASK_*`, `TEXT_*`, `LOCALE_INDEX_ADDR`) |
| `zplugin` | `dict` | Yes | AnyZCam SAPLUGIN metadata: `vendor`, `model`, `firmware`, `region`, `region_id`, `base` (e.g. `0x160000` in `P0` NOR), `unit_bytes`, `name`, `loader_name` |
| `ptp_identity` | `list` | Yes | Accepted `(model_strings, version_strings)` pairs for PTP `DeviceInfo` validation |
| `card_boot_hooks` | `list` | Yes | Verified slot-0 card mount/status helper VAs checked by the loader builder |
| `card_capacity` | `dict` | Yes | Slot-0 capacity/stream lookup proof: `chain`, `loop`, `error` |
| `card_format` | `dict` | No | Safe Format hook spec: `format_site`/`_before`/`_sig`, `format_mbr_site`/`_before`/`_sig`, `drive_resolve`, `mkdir`/`_before`, `rmdir`/`_before`, `setattr`/`_before`, `media_dirs` |
| `nvm_guard` | `dict` | No | 5 `DataService` NVM hooks (`write_schema`, `read_schema`, `write_block`, `read_block`, `erase_block` with `*_site`/`*_before`/`*_sig`), `block_table`, `block_table_count`, `block_ids` |
| `nor_access` | `dict` | No | Stock SPI NOR mutex & request queue descriptors: `create_call`, `create_target`, `event_wait`, `lock`, `mutex`, `requests`, `store`, `try_lock`, `unlock` (optional `try_lock_checks`, `layouts`) |
| `nor_resource` | `dict` | No | Stock NOR resource & DMA descriptor table: `table`, `limit`, `group`, `descriptor`, `describe`, `describe_inner`, `getter`, `getter2`, `getter2_check`, `getter2_rom`, `inner`, `bank_select`, `copy`, `copy_submit`, `copy_xlate`, `copy_wait`, `copy_event_wait`, `latched`, `direct_latched`, `layout` |
| `nor_cpu` | `dict` | No | CPU NOR XIP-to-DDR redirect primitives: `alloc`, `free`, `mmu_*`, `mutex*`, `spin_*`, `event*`, `irq_*`, `is_irq`, `worker`, `worker_cache_fn`, `worker_callback_branch`, `callback`, `callback_wrapper`, `clear`, `post`, `peer_park_end`, `thunk_cache_1/2`, `extra_protected` |
| `build` | `dict` | Yes | Builder outputs & identity: `builder`, `candidate_file`, `candidate_sha_key`, `core_hooks`, `elf_file`, `bin_file`, `card_port_attach`, `debug_identity_header`, `debug_identity_symbol`, `native_namespace`, `record_identity`, `verify_mode` |
| `builder_spec` | `dict` | No | Platform build graph: `mode`, `legacy_builder`, `platform_dir`, `platform_sources`, `linker_script`, `symbol_prefix`, `debug_identity_arrays`, `menu_hooks`, `ptp_preimages`, `addr_map` (optional `sysc_event_table`) |
| `displaced_sites` | `dict` | Yes | Displaced original instruction extraction VAs (`fx_*_system_original`, `navigate`, `ptp_original_lookup/operations/session`, `rtos_original_printf`) |
| `font_sites` | `dict` | No | Font scope hook verification sites: `sha256`, `prefix`, `lock`, `unlock`, `line_probe`, `measure`, `set_layout`, `enter` |
| `ui_dispatch_sites` | `dict` | No | Native UI event-loop verification sites: `sha256`, `poll`, `wait`, `event_wait`, `event_group`, `current_task`, `event_set`, `event_set_native`, `wake_reference`, `wake_mask`, `loops`, optional `argument_setups`, `wake_imm_word_hex` |
| `ui_condition_abi` | `list` | Yes | 3-element `[va, size, notes]` pin for stock menu visibility/condition ABI |
| `abi_evidence` | `list` | Yes | Relative repo paths documenting/verifying this target's ABI |
| `observation` | `dict\|null` | No | Optional Template-1 fixed observation profile (`base_sha256`, `package_sha256`, `pool_start`, `pool_end`, `stride`, `segments`; present on `zr-c110`, omitted on `zr-c200` which uses `builder_spec.addr_map`, and omitted on `z9-c532`/`z9-c533`/`z63-c201`) |
| `c110_display_abi` | `dict\|null` | No | Optional display ABI verification metadata (`label`, `analysis_capture_sha256`, `functions`, `caller_ranges`) |
| `c110_file_abi` | `dict\|null` | No | Optional file ABI verification metadata (`label`, `analysis_capture_sha256`, `ranges`) |
| `c110_menu_image` | `dict\|null` | No | Optional menu-image hook verification map (`version`, `sha`, `bytes`, `hooks`, `ptp_hooks`, `ptp_info_hooks`, `startup_hooks`, `rtos_hooks`, `navigation_hooks`, `ui_dispatch_hooks`, `font_scope_hooks`, `font_line_probe`, `supports_analysis_capture`) |

Additional optional top-level override keys supported by `host/profile_registry.py`: `boot_drive` (single uppercase ASCII drive letter, default `'A'`), `data_header_offsets`, `namespace_base`, `boot_max_drive_index`, `boot_alias_address`, `port_version`, `port_author`, and `port_copyright`.

Validate the new JSON descriptor immediately with `python -m unittest tests/test_profile_registry.py` (`validate_target_descriptors()`).

## 2. Implement the 7-file `FxCorePort v4` thin Port

Create `src/platform/<target>/` containing strictly the pure-data profile tables and minimal AArch64 displaced hook gates (`7` files):

| File | Responsibility |
| --- | --- |
| `hal_profile.c` | Exports immutable `FxPortServicesV4` (`264 B`), `FxPortHal` (`264 B`), `FxPortBoardProfile` (`584 B`), `FxPortAboutInfo` (`48 B`, contributor string & optional `FxAboutEasterEgg *` `56 B`, default `NULL` so `Port Contributors` `0x7fe3` opens the Contributors list), `FxPortInstallSpec` (`192 B`), `FxPortSafeFormatSpec` (`88 B`), `FxPortNvmSpec` (`160 B`), `FxPortNorBoardSpec` (`80 B`), optional pure-data `FxPortObservationProfile` (`80 B`), `FX_PORT_DEFINE_PTP_IDENTITY(...)`, and `FX_PORT_DEFINE_METADATA(...)`. |
| `display_profile.c` | Immutable `FxNativeDisplayProfile` / OpenVG framebuffer descriptor tables (zero Core display logic). |
| `ui_dispatch_profile.c` | Immutable UI/event/navigation descriptors and Setup template row index (`+2`). |
| `rtos.c` | Minimal RTOS monitor profile table (no duplicated Core RTOS/Linux code). |
| `startup_trampoline.S` | Displaced AArch64 hook gates for startup, menu, Safe Format, NVM Guard, and NOR routes (including generated `.inc` preimage windows from `host/displaced.py`). |
| `ptp_trampoline.S` | Displaced PTP lookup, session, and operations-extension hook gates. |
| `rtos_printf.S` | Displaced RTOS `printf` capture gate for `USB Debug` output. |

### `FxCorePort v4` NULL-Fallback Convention

Thin Ports leave optional HAL pointers `NULL` (`0`) whenever Core's generic implementation suffices:

- `FX_PORT_PTP_STATE_FN = 0`: Core drives PTP polling and buffer negotiation (`fx_port_ptp_ensure_buffers()` / `fx_port_ptp_try_detach_buffers()`) directly. Never call stock `PTP_BUF_FN()` outside active USB callbacks (pre-USB returns `0x0c` across all 5 EXPEED 7 ROMs); supply only verified `PTP_LEN_FN` (`0x1FFFF8`) and USB-callback-safe payload hooks.
- `FxNativeRtosProfile.mmu_attributes = NULL` / `mmu_protect = NULL`: Core falls back automatically to `fx_native_mmu_query_attr_locked()` and `fx_native_mmu_protect_all_roots()`.
- `FxPortServicesV4.observation = NULL`: Core automatically provides generic Template 2 (`FX_OBS_TEMPLATE_CUSTOM`, 1..16 segments) read-only observation with full 9/9 PTP parity (`FX_PTP_CAPABILITIES = 511`).
- `about.easter_egg = NULL`: Core renders `Port Contributors` (`0x7fe3`) on About page `0x7002` as enterable and opens the paged Port Contributors list (`FX_ABOUT_DOC_PORT_CONTRIBUTORS`); supplying an active `FxAboutEasterEgg` replaces the list view with the easter egg page/scene.

Never add camera-specific capture, sensor-trace, or event-trace hooks to a Port; report unsupported capabilities as unavailable (`0`) rather than stubbing success.

### `FxPortServicesV4` Boundary Struct Reference (`include/fenestra_port_services.h`)

Constants: `FX_PORT_SERVICES_ABI = 4`, `FX_PORT_MAX_ROUTES = 256`, `FX_PORT_MAX_SETUP_ROWS = 96`. Every immutable struct crossing Core <-> Port is hashed into the 25-word `"FXPORT-ABI-v4:"` semantic digest:

| Struct | Size | Exact Fields |
| --- | ---: | --- |
| `FxPortServicesV4` | `264 B` | `abi` (`4`), `bytes` (`264`), `callbacks` (`FxPortCoreCallbacks`), `hal`, `board`, `install`, `safe_format`, `nvm`, `nor_board`, `observation`, `rom_bindings`, `rom_binding_count`, `reserved_v4`, `display_ui` (`FxPortServiceDisplayUi`: `display`, `ui_dispatch`, `font`), `comm` (`FxPortServiceComm`: `ptp`, `linux_ipc`, `rtos`, `startup_files`), `nor` (`FxPortServiceNor`: `nor_cpu`) |
| `FxPortCoreCallbacks` | `120 B` | Optional overrides (`NULL` in thin v4 Ports -> Core defaults): `allocate`, `release`, `delay_ms`, `now_ms`, `ram_writable`, `module_fault`, `module_loaded`, `apps_flush_native`, `ui_flush_owner`, `patch_ddr`, `patch_context`, `card_io`, `startup_io`, `nvm_io`, `observation_io` |
| `FxPortHal` | `264 B` | `menu` (`FxPortMenuBundle`: `state_magic`, `startup_meta_magic`, `ptp_meta_magic`, `nav_terminal`, `nav_back_event`, `nav_select_events[4]`, `nav_compact_prefix`, `nav_compact_terminal_index`, `page_close_cb`, `entry_link_action`, `setup_row_id_fenestra`, `setup_row_id_wonder`, `reserved0`), `ui` (`FxPortDisplayUiBundle`: `current_page`, `layout`, `visibility`, `text`, `editor`, `reader`, `title`, `dialog`, `menu_draw`), `comm` (`FxPortCommBundle`: `ptp_capabilities`, `ptp_identity`, `system_original`, `navigate_original`, `ptp_original_lookup`, `ptp_original_session`, `ptp_original_operations`) |
| `FxPortBoardProfile` | `584 B` | `model`, `version`, `tag`, `boot_flag_path`, `startup_slot0_path`, `startup_slot1_path`, `application_sha256[32]`, `module_identity[32]`, `record_identity`, `ptp_version_code`, `card_stream_limit`, `card_stream_exhausted`, `boot_drive`, `reserved0`, `ddr_min`, `ddr_max`, `heap_{allocate,release}`, `task_{create,resume,delay}`, `card_{open,read,write,close,unlink,rename,dir_open,dir_next,dir_close}`, `evt_{create_2nd,init_2nd,shutdown,shutdown_cancel,all_app_ready,app_ready_sync,app_ready,card_mount}`, `setup_page_id`, `setup_stock_row_count`, `setup_template_row_index`, `setup_first_text_id`, `setup_template_text_id`, `stock_text_count`, `stock_language_count`, `menu_stay_selector`, `menu_back_selector`, `reserved1`, `setup_descriptor`, `setup_header`, `setup_rows`, `setup_events`, `page_roots`, `text_count_addr`, `locale_index_addr`, `text_pool_root`, `font_map_root`, `text_offsets_root`, `text_attr_root`, `menu_nav_table`, `menu_navigate_group`, `gui_{mutex,lock_fn,unlock_fn,current_page,find_row,row_child,mark_dirty,compositor_submit,compositor_ctx,value_child_id,arrow_child_id,title_child_id,row_stride,value_stride}`, `reserved2`, `about` (`FxPortAboutInfo`, `48 B`) |
| `FxPortRoute` | `24 B` | `gate` (`u64`), `site` (`u32`), `before` (`u32`), `link` (`u32`), `reserved` (`u32`) |
| `FxPortInstallSpec` | `192 B` | `routes`, `route_count`, `max_drive_index`, `phase_word` (`_Atomic uint32_t *`), `ddr_min`, `ddr_max`, `control_address`, `alias_address`, `alias_slot_address`, `progress_address`, `mmu_context`, `ctx_{map,unmap,protect,attributes}`, `boot_{map,unmap,attributes}`, `invalidate_all`, `drive_{index,status}`, `heap_{allocate,release}`, `task_delay`, `boot_drive`, `reserved` |
| `FxPortSafeFormatSpec` | `88 B` | `allocate`, `release`, `dir_{open,next,close}`, `unlink`, `rmdir`, `mkdir`, `setattr`, `media_dirs`, `media_dir_count`, `boot_drive` |
| `FxPortNvmSpec` | `160 B` | `masks`, `mask_words`, `replay_count`, `replay_specs`, `ram_lo`, `ram_hi`, `allocate`, `release`, `open`, `read`, `write`, `close`, `unlink`, `mkdir`, `task_delay`, `boot_drive`, `tag6[8]`, `target_sha256[32]` |
| `FxPortNorBoardSpec` | `80 B` | `nor_origin`, `nor_length`, `request_mutex`, `try_lock`, `unlock`, `describe`, `max_resource`, `latched_count`, `code_begin`, `code_end`, `latched_slots` |
| `FxPortObservationProfile` | `80 B` | `segments`, `segment_count`, `io_flags`, `describe_caps`, `reserved`, `pool_start`, `pool_end`, `verify_mgr_entry`, `verify_pool_stride`, `verify_pool_w0`, `verify_pool_w1`, `verify_pool_count`, `verify_seg_a0`, `verify_seg_a1`, `verify_seg_b0`, `verify_seg_b1` |

## 3. Generate displaced instructions and verify bindings

`host/displaced.py` extracts original instructions from the SHA-256-verified stock firmware into local generated `.inc` files, rejecting unsupported PC-relative `ADR`/`ADRP`/literal loads or relative branches inside displaced windows. For every hook, verify its virtual address, original instruction length/digest, register/stack convention, call vs tail-branch behavior, continuation address, reentrancy, and IRQ/task context.

Verify named bindings (`rtos.memory.allocate`, `camera.card.*`, `camera.display.scene`, `rtos.mmu.*`, etc.) with explicit ABIs (such as `aapcs64-u64x8`), context constraints, and owner-lifetime retention rules.

## 4. Enforce binary ratchets, ROM contracts, and multi-scale gates

Every new Port must pass all offline binary and contract checks before hardware bring-up:

```sh
# 1. Build loader, universal Core, thin Port, and replay-verified .zplugin
python fenestra.py dist --firmware <target>=inputs/<target>-main.bin --output build/dist --overwrite

# 2. Enforce Frozen Loader (<= 8,192 B, data_bss=0, simd_fp=0)
python host/verify_frozen_loader.py

# 3. Enforce binary ELF ratchets (Port <= 24 KiB, <= 25 imports, 0 Core C; 0 dead Core exports)
python host/verify_architecture_boundaries.py --ratchet-check \
  --core-elf build/card-core/main.elf \
  --port-pair build/dist/card/FENESTRA/PORTS/P_<TAG6>.BIN:build/<target>-card/port.elf

# 4. Enforce 5-ROM hardware contracts (hooks, Safe Format, NVM Guard, NOR, OSCOM POOL, PTP buffer)
python host/verify_target_rom_contracts.py --firmware <target>=inputs/<target>-main.bin

# 5. Replay-verify SAPLUGIN v6 .zplugin
python fenestra.py zplugin-inspect build/dist/plugins/<target>-loader.zplugin \
  --target <target> --original inputs/<target>-main.bin

# 6. Run full strict verification suite (Scales 1–4)
python -B fenestra.py verify --strict --firmware <target>=inputs/<target>-main.bin
```

## 5. Staged emulation and hardware bring-up

Test in order: (1) stock baseline boot; (2) inactive cold boot (`Enable: Off`) and clean shutdown; (3) `USB Debug` 9/9 PTP parity in inactive & `Safe mode`; (4) `Enable -> Next On` early-boot activation, module discovery, `INDEX.FXC`, and 4-tier lifecycle (`RESIDENT`, `ONESHOT`, `ON_DEMAND`, `DORMANT`); (5) `About` 7-row UI, WonderLantern apps, touch/joystick navigation; (6) Safe Format & Virtual NVM persistence; (7) fault isolation, `SHUTDOWN_CANCEL`, abnormal-shutdown `Safe mode`, and restart recovery.

Distinguish static analysis, Unicorn emulation, full-system QEMU, and physical-device results strictly (`physical_qualified: false` until verified on real camera hardware).

## Port deliverables

Provide `targets/<target>.json`, the 7 files under `src/platform/<target>/`, documented native binding differences, exact stock `MAIN`/`EG` SHA-256 digests, and updated `SOURCE-INVENTORY.json` passing `verify_source.py --distribution`. Never commit vendor disassembly, raw firmware bytes, card dumps, or private workstation paths.
