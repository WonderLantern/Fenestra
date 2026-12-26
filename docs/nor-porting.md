# NOR Port integration

The shared Core implements unified transparent `SOLID + SNOR_USER` `.nor`
substitution (`FNOR` v1 / `camera.nor.redirect/v1`) as well as the lower-level
`camera.nor/v1` and `FNR1` range/snapshot primitives. Each Port supplies the
verified original-source windows, RTOS request-mutex callbacks, and 8 NOR
interception routes. Replacement locations and content come exclusively from
modules and card `.nor` files; they are never hardcoded in model profiles.

## Original-code evidence

The original image is checked by its complete application hash before these
bindings are generated. `host/inspect_nor_access.py` additionally checks the
mutex creation/store, the five request wrappers' address construction and
lock/completion/unlock calls, and the poll function's return conventions.

The following bindings illustrate ZR C1.10 and Z9 C5.32; Z6III C2.01 supplies the same 8-route contract from `host/platform_profiles.py` (with its independently pinned application hash and inspectors).

| Binding | ZR C1.10 | Z9 C5.32 |
| --- | --- | --- |
| Request mutex RAM slot | `0xa030f0348` | `0xa02f3faf8` |
| Poll mutex | `0x40180004` | `0x40180004` |
| Release mutex | `0x401805a4` | `0x4018058c` |
| Worker entry | `0x40eb21e4` | `0x40ca8850` |
| Callback-request wrapper | `0x40eb2148` | `0x40ca87b4` |

Normal write, erase, device-ID and callback requests hold the mutex until
their worker acknowledges completion. The worker coordinates two peer tasks,
waits for their parked acknowledgements, masks its IRQs, performs the requested
operation, resumes peers, and finally signals completion. This is stronger
than observing a busy flag once. The reader polls the same mutex and performs
only its synchronous aligned loads while holding it.

The callback-request wrapper is recorded as evidence, **not exported or called
by the read service**. CPU parking does not prove that a DMA engine has stopped,
nor that every unrelated MMU writer has finished a transaction.

## Substitution mechanisms and safety boundaries

Fenestra separates NOR substitution by hardware access path rather than
hooking `memcpy` or rewriting arbitrary byte patterns:

- **CPU instruction fetch and direct loads (`SOLID`)**: handled by the
  `SOLID` CPU XIP MMU adapter below (4 KiB shadow pages under the unified
  IRQ+FIQ-masked MMU spinlock), while `SNOR_USER` deliberately receives zero
  MMU shadow pages.
- **Public resource getters and synchronous DMA (`SOLID` + `SNOR_USER`)**:
  handled transparently across `[0x40200000, 0x48000000)` by the 3 public
  resource-pointer routes (plus CAS-updated latched CMOS BSS slots) and the
  `copy_submit` DMA route below.
- **Optional consumer-scoped adapters (`FxNorReadLease` / `FxNorImage`)**:
  for custom module-hooked readers that want an isolated `FNR1` snapshot or a
  dedicated contiguous RAM copy without publishing a global overlay, Core
  additionally exposes `camera.nor/v1`, `camera.nor.window/v1`, and
  `camera.nor.api/v1`.

Original settings/update paths may read a resource and subsequently persist
it. Internal writer paths (e.g. `0x40f810d8`) are never routed, ensuring
persistence and updater consumers never observe overlaid bytes as stock flash.

## Installed routes and unified SOLID + SNOR_USER coverage

Card Ports install **eight** NOR-substitution routes per target, each
independently checked against the complete pinned application image:

1. **Public resource-pointer routes (3 sites)**: routes all three public
   resource getter tail branches — `getter1` (`0x40f80fb4` ZR / `0x40d700f0`
   Z9) and `getter2` cached-resource branch (`0x40f80fec` ZR / `0x40d70128` Z9)
   through `fx_card_nor_pointer_gate`, plus `getter2` uncached ROM-pointer
   branch (`site3` at `0x40f80ff8` ZR / `0x40d70134` Z9, calling `getter2_rom`
   `0x40f82db4` ZR / `0x40d71990` Z9) through `fx_card_nor_rom_pointer_gate`.
   The original inner reader still runs first; a lock-free O(1) lookup returns
   a 64-byte cache-line-aligned RAM copy for any affected resource in
   `[0x40200000, 0x48000000)` (both `SOLID` and `SNOR_USER`, whether cached or
   ROM-backed), preserving LR, x1–x18, stack alignment, and NZCV, and
   atomically synchronizing early-boot latched CMOS sensor BSS pointers via CAS
   against either `info.cache` or `rom_va`. Internal writer paths (e.g.
   `0x40f810d8`) are never routed, and zero MMU shadow pages are placed over
   `SNOR_USER`.
2. **Unified synchronous DMA submission route (`copy_submit`)**: routes
   `copy_submit` (`0x40eb4a30` ZR / `0x40cab09c` Z9; ABI `w0=channel, x1=dst,
   x2=src, w3=bytes, x4=desc`) through `fx_card_nor_copy_submit_gate` across
   `[0x40200000, 0x48000000)`. Non-NOR or non-intersecting transfers
   tail-call original `copy_submit` with zero allocation; intersecting linear
   transfers run a two-phase preflight (verifying descriptor alignment,
   `d[14..17] == 0`, physical destination contiguity via `copy_xlate`, and
   physical DDR destination windows — cached 1 GiB `[0xa00000000, 0xa40000000)`
   and uncached 2 GiB `[0x840000000, 0x8c0000000)`) before issuing chunk 0, split
   across original NOR spans and PoC-cleaned DDR RAM chunks with automatic
   beat-width downgrade on unaligned sub-chunks, and pin `active_copiers` so
   retired `FxNorSpanTable` / replaced `active_raw` buffers are freed only
   after all in-flight DMA copies complete.
3. **NOR callback wrapper route**: routes `0x40eb2148` ZR / `0x40ca87b4` Z9 to
   `fx_native_nor_callback_wrapper`, fixing the stock race where the shared
   callback slot (`0xa030f0340` ZR / `0xa02f3faf0` Z9) was written before
   acquiring the NOR request mutex, and unlocking `NOR_mutex` / clearing
   `*p->callback` cleanly if `p->post` fails.
4. **MMU mutator lock gates (3 sites)**: routes `mmu.context.unmap`
   (`0x40172380`), `mmu.context.map` (`0x40172b88`), and `mmu.context.protect`
   (`0x401731c0`) through `fx_native_nor_mmu_enter` / `fx_native_nor_mmu_leave`
   using an eagerly initialized, SIMD-free recursive MMU spinlock with IRQ+FIQ
   masking (`daifset #3`, avoiding stock `spin_init`'s `movi d0`) shared across
   `native_nor_cpu`, `native_hook_pages`, and `resident_native`. Unmap forces
   break-before-make TLB invalidation (`tlbi = 1u`), and view-copy `allocated[]`
   L3 page-table bitmaps are refreshed and committed strictly under that lock.

| Original entry | ZR C1.10 | Z9 C5.32 |
| --- | --- | --- |
| `SOLID` CPU XIP overlay window | `[0x40200000, 0x46400000)` | `[0x40200000, 0x45980000)` |
| `copy_submit` + resource cache window | `[0x40200000, 0x48000000)` | `[0x40200000, 0x48000000)` |
| Public pointer getter 1 / tail route | `0x40f80fa4` / `0x40f80fb4` | `0x40d700e0` / `0x40d700f0` |
| Public pointer getter 2 / cache tail route | `0x40f80fb8` / `0x40f80fec` | `0x40d700f4` / `0x40d70128` |
| Public pointer getter 2 ROM tail route (`site3`) / reader | `0x40f80ff8` / `0x40f82db4` | `0x40d70134` / `0x40d71990` |
| Original inner reader | `0x40f82cd0` | `0x40d718ac` |
| Descriptor getter | `0x40f80f24` | `0x40d70060` |
| Maximum resource ID | 100 | 95 |
| Latched CMOS `"SZIN"` resource / BSS slot | `0x64` / `0xa057b0340` | `0x5f` / `0xa04c22980` |
| Synchronous DMA `copy_submit` | `0x40eb4a30` | `0x40cab09c` |
| Callback-request wrapper | `0x40eb2148` | `0x40ca87b4` |
| Callback post / clear | `0x40eb1e04` / `0x40eb1e44` | `0x40ca8470` / `0x40ca84b0` |
| MMU unmap / map / protect | `0x40172380` / `0x40172b88` / `0x401731c0` | `0x40172380` / `0x40172b88` / `0x401731c0` |

`host/inspect_nor_resource.py` and `host/inspect_nor_cpu.py` verify both
firmware images independently. The Port merges all coordinator, allocator, IRQ,
NOR worker, and kernel/Loader/Core/Port reservation (`0x40160000..0x40200000`)
ranges together with resource helpers and displaced Port route addresses into
`FxNorCpuNativeProfile.protected_ranges`:
- For **DDR-backed `SOLID` `.text` (and `LIVE_DATA`)**, `target()` checks
  `protected_ranges` at **exact byte granularity**, allowing in-place DDR
  patches to coexist cleanly on the same 4 KiB page as a displaced Port route
  while consuming zero L3 tables and zero shadow pages.
- For **true SPI NOR XIP**, `target()` rounds to 4 KiB page boundaries and
  pre-allocates L3 tables from Fenestra's self-managed `FxNativeL3Pool`
  (`src/native_mmu_engine.c`, up to `4096` tables, allocated outside spinlocks
  and never touching Nikon's `allocated[20]` bitmap), splitting 1 GiB / 2 MiB
  blocks via ARMv8 BBM (clearing Contiguous hint bit 52) across all active MMU
  roots collected inside `fx_native_mmu_lock_enter`.

Native snapshot reads verify `AT S1E1R == table_pa` and recover unmodified
bytes transparently across both DDR in-place spans and SPI NOR shadow pages.

## Scope and remaining boundaries

- Because `card-loader` and `card-port` block Stage-4 `NonReleasePhase` startup
  before `Create2nd` until card mounting and auto-activated `.wlm`/`.nor`
  modules finish activating (without modifying Nikon's `LOADER` partition
  `[0x40000000, 0x40160000)`), all Stage-4 consumers — including CMOS driver
  init, `copy_submit` DMA loads, and resource getters — already observe active
  `.nor` and EL1 `.wlm` overrides from their first execution.
- CPU XIP shadow pages apply strictly to `SOLID`; `SNOR_USER` is covered through
  cached resource pointer overrides (plus verified latched CMOS BSS slots) and
  `copy_submit`, without placing MMU shadow pages over `SNOR_USER`. Stage 1–3
  boot code that runs before `Create2nd` (card-mount prerequisites) and
  hardware engines bypassing `copy_submit` (such as literal physical-address
  accelerator loaders like CEVA XM6) require an EL1 native resident module
  (`v4`) or explicit consumer reload.
- Host fixtures, unit tests, and dual-target Core/Port ELF builds verify code
  structure, transaction state machines, and firmware bindings offline. They do
  **not** constitute physical camera testing or flashable safety approval.
