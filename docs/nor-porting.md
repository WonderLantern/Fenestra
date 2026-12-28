# NOR Port integration

The shared universal Core (`BOOT.BIN`) implements unified transparent `SOLID + SNOR_USER + Live DDR` `.nor` substitution (`FNOR` v1/v2, `camera.nor.redirect/v1`) as well as the lower-level `camera.nor/v1` and `FNR1`/`FNR2` range/snapshot primitives. Each thin Port supplies only verified original-source windows, RTOS request-mutex descriptors, and **8 NOR interception routes** derived declaratively from `targets/<target>.json`. Replacement locations and content come exclusively from modules and external card `.nor` files — never hardcoded in camera profiles.

## Original-code evidence (all 5 targets)

Each original firmware image is checked by its complete application SHA-256 before bindings are generated. `host/inspect_nor_access.py`, `host/inspect_nor_resource.py`, and `host/inspect_nor_cpu.py` independently verify mutex creation/storage, the five request wrappers, resource getters, DMA submit/translate paths, and MMU mutator entrypoints across all five supported EXPEED 7 profiles (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`):

| Binding | `zr-c110` | `zr-c200` | `z9-c532` & `z9-c533` *(note 1)* | `z63-c201` |
| --- | --- | --- | --- | --- |
| `nor_layout_offset` (in `MAIN`/`EG`) | `0x53b3280` | `0x5491ce0` | `0x4db9d80` | `0x5464268` |
| Request mutex RAM slot | `0xa030f0348` | `0xa031c2348` | `0xa02f3faf8` | `0xa03054d58` |
| Callback RAM slot | `0xa030f0340` | `0xa031c2340` | `0xa02f3faf0` | `0xa03054d50` |
| Release mutex (`mutex_unlock`) | `0x401805a4` | `0x401805a4` | `0x4018058c` | `0x40185d18` |
| Callback-request wrapper | `0x40eb2148` | `0x40eb2090` | `0x40ca87b4` | `0x40ca8660` |
| Callback `post` / `clear` | `0x40eb1e04` / `0x40eb1e44` | `0x40eb1d4c` / `0x40eb1d8c` | `0x40ca8470` / `0x40ca84b0` | `0x40ca831c` / `0x40ca835c` |

Normal write, erase, device-ID, and callback requests hold the NOR request mutex until their worker acknowledges completion. The worker coordinates peer tasks, masks IRQs, executes the operation, resumes peers, and signals completion. The callback-request wrapper is recorded as evidence and fixed against its stock mutex-ordering race, **not exported or called by the read service**.

## Substitution mechanisms and safety boundaries

Fenestra separates NOR substitution by hardware access path rather than hooking `memcpy` or rewriting arbitrary byte patterns:

- **CPU instruction fetch and direct loads (`SOLID` + Live DDR `.data`)**: DDR-backed `SOLID` `.text` and `FX_NOR_ENTRY_LIVE_DATA` spans patch in place at exact byte granularity (`fx_native_mmu_patch_ddr_in_place()`, zero L3 splits, zero shadow pages). True SPI NOR XIP `SOLID` pages use 4 KiB DDR shadow pages pre-allocated from Core's self-managed `FxNativeL3Pool` (`src/native_mmu_engine.c`, up to `4096` tables, allocated strictly **outside** spinlock/IRQ-off and never touching Nikon's `allocated[20]` bitmap) under the unified IRQ+FIQ-masked MMU spinlock (`fx_native_mmu_lock_enter/leave`). `SNOR_USER` deliberately receives zero MMU shadow pages.
- **Public resource getters and synchronous DMA (`SOLID` + `SNOR_USER`)**: handled transparently across `[0x40200000, 0x48000000)` by the 3 public resource-pointer routes (plus CAS-updated latched CMOS BSS slots) and the `copy_submit` DMA route.
- **Optional consumer-scoped adapters (`FxNorReadLease` / `FxNorImage`)**: Core additionally exposes `camera.nor/v1`, `camera.nor.window/v1`, and `camera.nor.api/v1` for module-hooked readers needing isolated `FNR1`/`FNR2` snapshots without global publication.

Internal writer paths (such as `0x40f810d8` on ZR C 1.10) are never routed, so stock persistence and updater consumers never observe overlaid bytes as stock flash.

## Installed routes and 5-target verified address matrix

Card Ports install **eight** NOR-substitution routes per target:

1. **Public resource-pointer routes (3 sites)**: intercepts `getter1` tail branch (`+0x10`), `getter2` cached-resource tail branch (`site2`: `+0x34` on ZR/Z9, `+0x30` on Z6III) via `fx_card_nor_pointer_gate`, and `getter2` uncached ROM-pointer tail branch (`site3`: `+0x40` on ZR/Z9, `+0x3c` on Z6III, calling `getter2_rom`) via `fx_card_nor_rom_pointer_gate`. The original inner reader runs first; a lock-free `O(1)` lookup returns a 64-byte cache-line-aligned RAM copy for any affected resource in `[0x40200000, 0x48000000)`, preserving LR, `x1`–`x18`, stack alignment, and NZCV, and atomically synchronizing early-boot latched CMOS sensor BSS pointers via CAS against `info.cache` or `rom_va`.
2. **Unified synchronous DMA submission route (`copy_submit`)**: routes `copy_submit` (`w0=channel, x1=dst, x2=src, w3=bytes, x4=desc`) through `fx_card_nor_copy_submit_gate` across `[0x40200000, 0x48000000)`. Non-intersecting transfers tail-call original `copy_submit` with zero allocation; intersecting linear transfers preflight descriptor alignment, `d[14..17] == 0`, physical contiguity via `copy_xlate`, and physical DDR destination windows (`[0xa00000000, 0xa40000000)` cached / `[0x840000000, 0x8c0000000)` uncached) before issuing chunk 0, splitting across original NOR spans and PoC-cleaned DDR chunks under Dekker `seq_cst` `active_copiers` pinning so retired `FxNorSpanTable` / `FxNorDdrMeta` / `FxNorGlobalSpan` buffers drain safely after in-flight copies complete.
3. **NOR callback wrapper route**: routes the callback-request wrapper to `fx_native_nor_callback_wrapper`, fixing the stock race where the shared callback slot was written before acquiring `NOR_mutex` and releasing `NOR_mutex` / clearing `*p->callback` on `p->post` failure.
4. **MMU mutator lock gates (3 sites)**: routes `mmu.context.unmap`, `mmu.context.map`, and `mmu.context.protect` through `fx_native_nor_mmu_enter` / `fx_native_nor_mmu_leave` under the eager SIMD-free recursive IRQ+FIQ-masked MMU spinlock (`daifset #3`), forcing ARMv8 Break-Before-Make TLB invalidation (`tlbi = 1u`) on unmap and refreshing page-table views strictly under the lock.

### Verified 5-Target NOR Route & Window Table

| Entry | `zr-c110` | `zr-c200` | `z9-c532` & `z9-c533` *(note 1)* | `z63-c201` |
| --- | --- | --- | --- | --- |
| `LOADER` window | `[0x40000000, 0x40160000)` | `[0x40000000, 0x40160000)` | `[0x40000000, 0x40160000)` | `[0x40000000, 0x40160000)` |
| `SOLID` mapped window | `[0x40160000, 0x46400000)` | `[0x40160000, 0x46400000)` | `[0x40160000, 0x45980000)` | `[0x40160000, 0x45980000)` |
| `SOLID` CPU XIP overlay window | `[0x40200000, 0x46400000)` | `[0x40200000, 0x46400000)` | `[0x40200000, 0x45980000)` | `[0x40200000, 0x45980000)` |
| `SNOR_USER` window | `[0x46400000, 0x48000000)` | `[0x46400000, 0x48000000)` | `[0x45980000, 0x48000000)` | `[0x45980000, 0x48000000)` |
| `getter1` / tail route (`+0x10`) | `0x40f80fa4` / `0x40f80fb4` | `0x40f826bc` / `0x40f826cc` | `0x40d700e0` / `0x40d700f0` | `0x40d71858` / `0x40d71868` |
| `getter2` / cache tail route (`site2`) | `0x40f80fb8` / `0x40f80fec` | `0x40f826d0` / `0x40f82704` | `0x40d700f4` / `0x40d70128` | `0x40d7186c` / `0x40d7189c` |
| `getter2` ROM tail (`site3`) / **`getter2_rom`** | `0x40f80ff8` / **`0x40f82cf8`** | `0x40f82710` / **`0x40f84410`** | `0x40d70134` / **`0x40d718d4`** | `0x40d718a8` / **`0x40d72fa4`** |
| Original `inner` reader | `0x40f82cd0` | `0x40f843e8` | `0x40d718ac` | `0x40d72f7c` |
| `describe` (descriptor getter) | `0x40f80f24` | `0x40f8263c` | `0x40d70060` | `0x40d717dc` |
| Maximum resource ID (`limit`) | `100` (`0x64`) | `100` (`0x64`) | `95` (`0x5f`) | `99` (`0x63`) |
| Latched CMOS `"SZIN"` ID / BSS slot | `0x64` / `0xa057b0340` | `0x64` / `0xa058db040` | `0x5f` / `0xa04c22980` | `0x63` / `0xa04ce57f0` |
| Synchronous DMA `copy_submit` | `0x40eb4a30` | `0x40eb4978` | `0x40cab09c` | `0x40caaf20` |
| MMU `unmap` / `map` / `protect` | `0x40172380` / `0x40172b88` / `0x401731c0` | `0x40172380` / `0x40172b88` / `0x401731c0` | `0x40172380` / `0x40172b88` / `0x401731c0` | `0x401744c0` / `0x40174ccc` / `0x401752f4` |

*(Note 1: `z9-c532` and `z9-c533` share identical code, NOR, NVM, and MMU VAs; `latched[0]` caller PCs shift by `+0x68` in `z9-c533` (`0x40f5c978`) while the BSS target slot remains `0xa04c22980`.)*

## Protected ranges and snapshot readback

Each Port merges all peer-parking helper, allocator, IRQ, NOR worker, kernel/Loader/Core/Port reservation (`0x40160000..0x40200000`), resource helper, `DataService` NVM Guard, and displaced Port route addresses into `FxNorCpuNativeProfile.protected_ranges`:

- **DDR-backed `SOLID` `.text` and `FX_NOR_ENTRY_LIVE_DATA`**: `target()` checks `protected_ranges` at **exact byte granularity**, allowing in-place DDR patches to coexist safely on the same 4 KiB page as a displaced Port route while consuming zero L3 tables and zero shadow pages.
- **True SPI NOR XIP**: `target()` rounds to 4 KiB page boundaries, draws pre-allocated L3 tables from `FxNativeL3Pool` (strictly outside spinlocks), and splits 1 GiB / 2 MiB blocks via ARMv8 Break-Before-Make (clearing Contiguous hint bit 52) across all active MMU roots collected under `fx_native_mmu_lock_enter`.

Native snapshot reads verify `AT S1E1R == table_pa` and recover true unmodified bytes transparently across both DDR in-place spans and SPI NOR shadow pages.

## Scope and boundaries

- Because `card-loader` and `card-port` run early-boot module activation before Stage-4 `Create2nd` (without modifying Nikon's `LOADER` partition `[0x40000000, 0x40160000)`), all Stage-4 consumers — including CMOS driver initialization, `copy_submit` DMA loads, and resource getters — observe active `.nor` and EL1 `.wlm` overrides from their first execution.
- CPU XIP shadow pages apply strictly to `SOLID`; `SNOR_USER` is covered through resource pointer routes (plus verified latched CMOS BSS slots) and `copy_submit`, with zero MMU shadow pages over `SNOR_USER`. Stage 1–3 code running before `Create2nd` and hardware engines bypassing `copy_submit` require an EL1 native resident module (`v4`) or consumer reload.
- Offline fixtures, sanitizers, 5-ROM disassembly audits, Unicorn, and 4-core QEMU verify code structure, MMU BBM, and firmware bindings (`physical_qualified: false` until qualified on physical hardware).
