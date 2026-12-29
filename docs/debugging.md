# USB/PTP and native debugging

## Connection, identity, and 5-target parity

Start the camera normally and enable `USB Debug` (`0x7ff7`) in the Fenestra menu. `USB Debug` is **decoupled from module activation** with full **9/9 `FX_PTP_*` capability parity (`FX_PTP_CAPABILITIES = 511`)** across all five supported EXPEED 7 targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`) — it can be toggled on and polled by the persistent Core port worker even when `Enable` is `Off` or the camera is in `Safe mode` (`B_<TAG6>.FLG`). Host tools use native PTP vendor operations (`0x95e0`–`0x95e3`); no maintenance mode, external root-shell utility, or replacement Windows driver is required. Importing a Python module does not open a device; an explicit CLI invocation opens the link.

- **Windows:** Uses WPD (`64 KiB` chunks, deterministic multi-camera matching via `WpdPtp.select_match`). COM type libraries are loaded from the system directory and generated caches go into a writable build/temp directory (never modifying read-only source trees).
- **Linux / macOS:** Uses PyUSB/libusb (`requirements-host.txt`). Pass `--serial <serial>` or `--device-index <N>` (or set `FENESTRA_PTP_SERIAL` / `FENESTRA_PTP_DEVICE_INDEX`) when multiple cameras are connected. Kernel drivers are detached only when explicitly requested via `--detach-kernel-driver` or `FENESTRA_PTP_DETACH_KERNEL_DRIVER=1`.
- **Profile selection:** Set `FENESTRA_PTP_PROFILE` (or `--profile`) to `zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`, or `auto`. Clients validate `DeviceInfo` model/firmware (`ZR` `1.10`/`2.00`, `Z 9`/`Z9` `5.32`/`5.33`, `Z 6_3`/`Z6_3`/`Z6III` `2.01`) before establishing an `FXP2` session.

## Transport, buffer negotiation, and lock-order contract

### 5-ROM PTP Buffer Contract & Live Core Slab Management

Core manages extended PTP transport buffers automatically inside `src/platform/common/port_ptp_shell.c` (`fx_port_ptp_ensure_buffers()` / `fx_port_ptp_try_detach_buffers()`):

- Built-in `FxPtp` buffers (`1,024 B` payload / `1,056 B` frame) are always available as a safe fallback.
- When `USB Debug` is enabled, Core queries **only** `prof->capacity()` (`PTP_LEN_FN`, cold-verified across all 5 stock ROMs to return pure immediate `0x1FFFF8 = 2,097,144 B`) and **never** calls `prof->payload()` (`PTP_BUF_FN`) outside an active USB PTP callback — because pre-USB `g_ptp_buf0 == NULL` causes `PTP_BUF_FN()` to return the unaligned low address **`0x0c`**, which would crash EL1 if dereferenced.
- Core allocates a single 64-byte-aligned contiguous slab (`3 × stride + 64`, `stride = align64(32 + pay)`) stepping down the OOM ladder **`256 KiB -> 64 KiB -> 16 KiB -> built-in 1 KiB`**, zeroes the slab outside `p->locked`, and binds it with `fx_ptp_attach_buffers()`.
- When `USB Debug` is disabled, Core revokes active observation, Linux, and RTOS sessions, sets `ptp_ext_detach_pending = 1`, and detaches via `fx_port_ptp_try_detach_buffers()` (automatically retried by `fx_port_ptp_poll()` if a worker job was `RUNNING`), scrubbing detached buffers outside `p->locked` before freeing.
- **Strict lock-order invariant:** **`ptp_ext_lock -> p->locked`** (never inverted; `ptp_ext_lock_acquire` yields boundedly when `wait = 1`, eliminating AB-BA deadlocks and `try_lock`-miss slab leaks).
- Camera-side polling adapts from `10 ms` idle down to `1 ms` during active bursts; host `ptp_client.py` honors the negotiated `payload_limit` (`1024..262144 B`) and uses adaptive fetch backoff (`2 ms -> 25 ms`).

### PTP Vendor Opcodes & Framing (`include/fenestra_ptp.h`)

| PTP Opcode | Name | Direction | Wire Payload |
| --- | --- | --- | --- |
| `0x95e0` | `FX_PTP_HELLO` | Device -> Host | `64 B`: `[0..3]` `"FXP2"`, `[4..7]` `2`, `[8..15]` `session = (gen<<32)\|seq`, `[16..19]` `payload_limit` (`1024..262144`), `[20..23]` `capabilities` (`511`), `[24..27]` `firmware`, `[28..31]` `1` (retained job slots), `[32..35]` `0`, `[36..39]` `flags & 5` (`bit0=privileged`, `bit2=FX_PTP_FLAG_CONTROL`), `[40..63]` NUL-terminated `model` |
| `0x95e1` | `FX_PTP_SUBMIT` | Host -> Device | `FXP2` `32 B` header + `payload_bytes` (`0..payload_limit`) |
| `0x95e2` | `FX_PTP_FETCH` | Device -> Host | `FXP2` `32 B` header + reply payload (`0..payload_limit`) |
| `0x95e3` | `FX_PTP_CONTROL` | Host <-> Device | Params: `(session_lo, session_hi, request_id, action)` where `action`: `0=STATUS`, `1=CANCEL`, `2=RELEASE`. Reply **`FXC1` `32 B`**: `[0..3]` `"FXC1"`, `[4..7]` `1`, `[8..11]` `request_id`, `[12..15]` `job` (`0=IDLE,1=QUEUED,2=RUNNING,3=DONE,4=CANCELLED,5=RELEASED`), `[16..19]` `cancel_requested`, `[20..23]` `response_bytes`, `[24..31]` `session` |

**`FXP2` Frame Header (`32 B`, little-endian):** `[0..3]` `"FXP2"`, `[4]` version (`2`), `[5]` flags, `[6..7]` `op` (`u16`, `1..9`), `[8..15]` `session` (`u64`), `[16..19]` `request_id` (`u32`, `>= 1`, monotonic), `[20..23]` `payload_bytes` (`u32`), `[24..27]` `status` (`0` on request; `FX_PTP_*` on reply), `[28..31]` IEEE CRC-32 computed with `[28..31]` zeroed.

**`FX_PTP_*` Status Codes:** `0` `OK`, `1` `ARGUMENT`, `2` `CLOSED`, `3` `STALE`, `4` `BUSY`, `5` `UNSUPPORTED`, `6` `INTEGRITY`.

A client has at most one request in flight. If `SUBMIT` succeeds but acknowledgement is lost, retain `(session, request_id)` and query `CONTROL` (`STATUS`) rather than blindly re-submitting a non-idempotent native command. Cancellation never undoes already-executed side effects.

## Complete 9/9 `FX_PTP_*` Wire Protocol Reference

| Op | Name | Request Wire Layout | Reply Wire Layout |
| -: | --- | --- | --- |
| `1` | `FX_PTP_STATUS` | empty (`0 B`) | `32 B`: `[0..3]` `ptp_version_code`, `[4..7]` `ptp_active`, `[8..11]` `ptp_capabilities` (`511`), `[12..31]` `0` |
| `2` | `FX_PTP_ECHO` | `0..payload_limit` raw bytes | Identical echoed bytes |
| `3` | `FX_PTP_DIAGNOSTICS` | empty (`0 B`) **or** `"PERF"` (`4 B`) | **`FXD1` `128 B`** (`0 B` req): `+0` `"FXD1"`, `+4` `1`, `+8` `128`, `+12` `phase`, `+16` `now_ms(u64)`, `+24` `error`, `+28` `task.id`, `+32` `activation`, `+36` `invocations`, `+40` `ctx_checks`, `+44` `ctx_errors`, `+48` `el0_entries`, `+52` `el0_exits`, `+56` `faults`, `+60` `mod_count`, `+64` `esr(u64)`, `+72` `elr(u64)`, `+80` `far(u64)`, `+88` `has_text_bank`, `+92` `ptp_gen`, `+96` `outstanding`, `+100` `mod_bytes`, `+104` `entry_offset`, `+108` `pkg_bytes`, `+112` `ptp_capabilities`, `+116..127` `0`. **`FXP1` `200 B`** (`"PERF"` req; CLI `host/ptp_client.py boot-perf`): `+0` `"FXP1"`, `+4` `1`, `+8` `200`, `+12` `0`, `+16..159` 18 × `u64` hardware `cntpct_el0` boot-stage ticks (`cntfrq_hz`, `port_read`, `port_install`, `dir_scan`, `startup_inspect`, `startup_arm`, `cache_load`, `nvm_latch`, `text_bank`, `discover`, `preflight`, `io`, `start`, `wait`, `early_load`, `deferred_load`, `cache_save`, `boot_settled_tick`), `+160..199` 10 × `u32` counters (`modules_enumerated`, `modules_accepted`, `single_open_hits`, `early_modules`, `deferred_modules`, `cache_hit`, `hw_crc32_used`, `single_read_hits`, `blind_opens_skipped`, `0`) |
| `4` | `FX_PTP_REGIONS` | empty (`FXR2`, `total <= 8`) **or** `<u32 cursor>` (`FXR3`, `4 B`, paged `<= 31` rows/page) | **`FXR2`** (`16 + 32N B`): `+0` `"FXR2"`, `+4` `2`, `+8` `rows`, `+12` `32`, then `N` × `32 B` rows (`id, flags=1, size, kind, start_u64, slot+1, kind`). **`FXR3`** (`32 + 32N B`): `+0` `"FXR3"`, `+4` `3`, `+8` `rows`, `+12` `32`, `+16` `total`, `+20` `next_cursor (or 0xffffffff)`, `+24..31` `0`, then rows. Odd IDs are retired package holes; even IDs are live module images (up to `64 MiB` package / `128 MiB` image). |
| `5` | `FX_PTP_READ_REGION` | `12 B`: `<u32 id, u32 offset, u32 n>` (`1..payload_limit`) | `n` bytes copied from validated region under `fx_port_slot_read_enter/leave()` |
| `6` | `FX_PTP_LINUX_BRIDGE` | `<u32 subop>` (`0..8`) + args (see Linux Bridge section below) | `FXB1` `48 B` (`op=0`), log ring chunk (`op=3`), `u32 seq` (`op=4`), agent reply (`op=5`), staging info (`op=8`) |
| `7` | `FX_PTP_RTOS_MONITOR` | `<u32 subop>` (`0..12`) + args (see RTOS Monitor section below) | `FXT1` `96 B` (`op=0`), `u64 PAR_EL1` (`op=1`), memory bytes (`op=2`), `FXS1` `64 B` (`op=4`), `op=9` binary slots, `op=12` `80 B` extended return |
| `8` | `FX_PTP_OBSERVATION` | `<u32 subop>` (`0..7`; `8=TRACE`, `9=FRAME` return `FX_PTP_UNSUPPORTED`) | `FXOV` `224 B` (`op=0`), `FXO1` `192 B` (`op=1/2/3/5/7`), `FXOR` record stream (`op=4`) |
| `9` | `FX_PTP_IDENTITY` | empty (`0 B`) | **`FXI1` `256 B`**: `+0` `"FXI1"`, `+4` `1`, `+8` `256`, `+12` `FX_PTP_VERSION(2)`, `+16` `FX_SERVICE_ABI(1)`, `+20` `FX_PLATFORM_ABI`, `+24` `1`, `+28` `capabilities(511)`, `+32` `firmware`, `+36` `FX_ABI`, `+40` `flags`, `+64` `application[32]`, `+96` `module_target[32]`, `+128` `build[32]`, `+160` `model[48]`, `+208` `revision[32]` |

## RTOS Monitor (`FX_PTP_RTOS_MONITOR`, `op = 7`)

`src/native_rtos.c` / `src/native_rtos_monitor.c` implement 13 sub-operations (`0..12`), `64 KiB` output capture (`FX_RTOS_OUTPUT = 65536`), and `2,048 B` command lines (`FX_RTOS_COMMAND_BYTES`):

| Subop | Name | Request Payload (after `<u32 subop>`) | Reply Payload & Behavior |
| -: | --- | --- | --- |
| `0` | `REGS` | empty | **`FXT1` `96 B`**: `"FXT1"`, `1`, `caps` (`63 \| 128 \| [64 if op=9]`), `0`, `CurrentEL`, `DAIF`, `TTBR0_EL1`, `TTBR1_EL1`, `TCR_EL1`, `MAIR_EL1`, `VBAR_EL1`, `TPIDRRO_EL0`, `CNTPCT_EL0`, `CNTFRQ_EL0` |
| `1` | `TRANSLATE` | `<u64 va, u32 write>` | `u64 PAR_EL1` via `AT S1E1R` / `AT S1E1W` |
| `2` | `READ` | `<u64 va, u32 n>` | `n` bytes; probes every 4 KiB page via `fx_translation_probe()` (returns `FX_PTP_ARGUMENT` on unmapped pages) and uses natural 8/4/2/1-byte volatile reads to preserve MMIO bus width |
| `3` | `WRITE` | `<u64 va, u32 n>` + `n` bytes | `<u32 written>`; probes every 4 KiB page (`AT S1E1W`), writes natural width, executes `dsb sy` |
| `4` | `STATUS` | empty | **`FXS1` `64 B`**: `"FXS1"`, `1`, `3`, `phase & 0xff`, `job`, `task_id`, `result_u64` (when `DONE`), `out_bytes`, `dropped`, `session_u64`, `gen`, `closed`, `timeout_ms`, `kind` |
| `5` | `EXEC` | `<u32 kind (0=cmd, 1=call), u32 timeout_ms>` + command string or `<u64 addr, 8×u64 args>` | `<u32 job>` |
| `6` | `READ_OUT` | `<u32 job, u32 off, u32 n>` | Captured `printf` output slice (`<= 64 KiB`) |
| `7` | `ACK` | `<u32 job>` | Empty (`FX_PTP_OK`); acknowledges and clears completed job |
| `8` | `CANCEL` | `<u32 job>` | Empty (`FX_PTP_OK`); marks job cancelled |
| `9` | `BIN` | `<u32 sub>` (`0=INFO`, `1=ALLOC u32 bytes`, `2=PREPARE u32 slot, u32 flags, u32 crc`, `3=FREE u32 slot`) | See programmable binary loader contract below (`16` slots × `<= 16 MiB`) |
| `10` | `RECOVER` | empty | Clears a timed-out/expired/revoked job once `worker_busy == 0` so the monitor recovers without rebooting |
| `11` | `CALL_EXT` | `<u64 addr, u32 timeout_ms>` + `560 B FxNativeCallFrame` (`stack_bytes <= 256`) | `<u32 job>`. Checks `CPACR_EL1` bit 20 before SIMD calls; if disabled, sets `phase = FX_RTOS_REVOKED`, `rejected = 1`, `closed = 0` without calling target so `fx_rtos_quiesced()` stays true (require `op = 10` `RECOVER` before next job) |
| `12` | `CALL_EXT_RESULT` | `<u32 job>` | `80 B` (`x0`, `x1`, `q0..q3`) once `phase == FX_RTOS_DONE` |

### Programmable USB Debug Binary Loader (`op = 9`) — Exact Cache & MMU Sequence

All five supported EXPEED 7 targets expose the 16-slot binary loader (`FX_RTOS_BIN_SLOTS = 16`, `<= 16 MiB` per slot, `FXT1` capability bit `6` / `0x40`):

- `sub = 0` (`INFO`): returns `16 + 16 × 24 = 400 B` (slot count, max size, page size, active count, per-slot address/span/bytes/state `0=empty, 1=rw, 2=rx, 3=dirty`).
- `sub = 1` (`ALLOC`): refuses with `FX_PTP_BUSY` if closed/revoked; allocates `span + 4096` to page-isolate `[aligned, aligned + span)` from neighboring stock heap metadata, verifies every 4 KiB page is writable (`(attr & 1) == 0`) with uniform `orig_attr`, and returns `<u32 slot, u32 span, u64 addr>`. Upload binary chunks via `op = 3` (`WRITE`).
- `sub = 2` (`PREPARE`): refuses with `FX_PTP_BUSY` while any job is running or closed/revoked; optionally checks IEEE CRC-32 (`flags & 1`); **strictly executes `bin_sync_icache()` (`dc cvau` over every cache line + `dsb ish; ic ialluis; dsb ish; isb`) BEFORE calling `rtos_mmu_protect()`** to drop write permission to RX (default) or RWX (`flags & 2`) across all SMP MMU roots under `fx_native_mmu_lock` (preventing `dc cvau` faults on restricted mappings); and **then executes `mmu_invalidate()` AFTER `rtos_mmu_protect()`**. Partial `mmu_protect` failure transitions the slot to `dirty` (`3`) and invalidates TLBs so callers never execute a half-protected region. Returns `<u64 addr, u32 bytes, u32 crc32>`.
- `sub = 3` (`FREE`): refuses with `FX_PTP_BUSY` while any job is queued/running or closed/revoked; restores `orig_attr` across all SMP MMU roots and invalidates TLBs before freeing heap memory (retaining as `dirty` if restoration fails, never returning RO/X pages to the stock heap).

`host/ptp_rtos.py load-exec` wraps `ALLOC -> chunked upload -> PREPARE (with CRC-32) -> submit_call -> acknowledge -> FREE` (pass `--keep` for resident helpers or `--writable` for RWX globals). Slots are **not** auto-freed on disconnect or revoke; callers loading code that outlives its entry return must pass `--keep` until callbacks/tasks stop or the camera reboots.

## Linux Bridge and Agent (`FX_PTP_LINUX_BRIDGE`, `op = 6`)

`src/native_linux.c` allocates a `128 KiB` `FXL3` self-describing shared window (`FX_LINUX_SHARED_BYTES = 131072`, `status_off = 128`, `req_off = 4096`, `res_off = 69632`, `slot_cap = 61432 B`, plus a `64 KiB` `FX_USB_LOG` ring) serialized by `command_running = 2` exclusive CAS and atomic `shared_load()`. RX cache invalidation (`read_invalidate()`) uses **pure `dc ivac`** (skipping `PAR_EL1` Device/NC pages) and never `dc civac` so CPU writebacks cannot clobber concurrent OSCOM DMA.

| Subop | Name | Request Payload | Reply / Behavior |
| -: | --- | --- | --- |
| `0` | `INFO` | empty | **`FXB1` `48 B`**: `"FXB1"`, `ver = 3`, `hooked`, `ready`, `shared_u64`, `nonce_u64`, `cmd_running`, `cmd_completions`, `dropped`, `seq` |
| `1` | `INIT` | `<u64 nonce>` | Initializes `FXL3` shared window |
| `2` | `RAW_SH` | `1..900 B` shell command | Executes raw Linux `sh` command. **Fail-closed safety contract:** unconstrained raw `sh` (`op = 2`) **unconditionally latches `launch_possible = 1`** (because arbitrary quoting, variables, or indirection can map `s->shared` or `stage_raw`), so revocation requires agent quiescence or reboot rather than relying on fragile substring filters. |
| `3` | `READ_LOG` | `<u64 off>` | `32 B` header (`base_u64, end_u64, running_bit0, dropped, count, 0`) + log bytes |
| `4` | `AGENT_SEND` | `4..slot_cap` request frame | `<u32 seq>` |
| `5` | `AGENT_RECV` | `<u32 seq>` | Agent reply frame (`8..slot_cap`) |
| `6` | `REVOKE` | empty | Revokes active bridge session and frees `stage_raw` once quiesced |
| `7` | `TYPED_BOOTSTRAP` | `<u32 stage (0..4), u32 serial, [b64]>` | Typed tmpfs bootstrap (`stages 0..2` keep `launch_possible == 0`; `stages 3..4` latch `launch_possible = 1`, with `stage 4` copying staged binary via `dd if=/dev/oscom_memhelper`) |
| `8` | `STAGE` | `<u32 sub>` (`0=ALLOC u32 total`, `1=WRITE u32 off + data`, `2=FINALIZE`) | Fast binary staging up to `16 MiB` with IEEE CRC-32: `sub 0` `<u64 base, u32 total>`, `sub 1` `<u32 written>`, `sub 2` `<u64 base, u32 bytes, u32 crc32>` |

The standalone Linux agent source is `linux/fenestra_agent.c` (`LIMIT = 65536 B`, `JOBS = 16`, `FILES = 32`, `RING = 131072 B`, `MAX_ARGV = 128`, `3600 s` job timeout, adaptive `50 us -> 2 ms` poll, configurable `FX_AGENT_HEARTBEAT_MS`, compatible with `FXL2` and `FXL3`). Once a direct child exits and is reaped (`j->done`), `JOB_CLOSE` closes inherited pipe descriptors so grandchildren cannot wedge job slots. Build with an AArch64 Linux cross-compiler capable of static linking:

```sh
python host/build_linux_agent.py --cc aarch64-linux-gnu-gcc --output-dir build/linux-agent
python host/ptp_linux.py --agent build/linux-agent/fenestra-agent info
python host/ptp_linux.py --agent build/linux-agent/fenestra-agent exec -- /bin/uname -a
```

## Read-Only Observation (`FX_PTP_OBSERVATION`, `op = 8`)

All five supported EXPEED 7 targets expose Core's generic read-only observation engine (`src/observation.c`: `512 KiB` ring buffer, `256` max records, `300 s` max duration, `maximum_hz = 10` (`period_ms >= 100`), circular `128`-slot nonce ring, built-in `DESCRIBE`, and generic Template 2 (`FX_OBS_TEMPLATE_CUSTOM`, `1..16` read-only segments per record); `zr-c110` and `zr-c200` also provide a pure-data Template 1 (`FX_OBS_TEMPLATE_FIXED`) profile). Subops `8` (`TRACE`) and `9` (`FRAME`) explicitly return `FX_PTP_UNSUPPORTED`.

| Subop | Name | Request Payload | Reply Payload |
| -: | --- | --- | --- |
| `0` | `DESCRIBE` | empty | **`FXOV` `224 B`**: `"FXOV"`, `1`, `224`, `caps (13 \| 256)`, `max_read`, `524288`, `300000`, `max_hz=10`, `256`, `128`, `default_tpl`, `t1_rec_bytes`, `boot_u64`, `activation_u64`, `build[32]@+96` |
| `1` / `2` | `SNAPSHOT` / `ARM` | `16 B nonce, u32 tpl (1\|2), u32 period (>=100), u32 dur (<=300000), u32 max (<=256), u32 flags (0\|1 allow_disconnect), u32 seg_cnt, [seg_cnt × 16 B {u64 addr, u32 len, u32 0}]` | **`FXO1` `192 B`**: `"FXO1"`, `1`, `192`, `phase`, `id`, `boot`, `activation`, `nonce[16]`, `tpl`, `flags`, `period`, `dur`, `max`, `records`, `used`, `524288`, `reason`, `error`, `start`, `end`, `freq`, `sha256[32]@+128` (when terminal), `build[32]@+160` |
| `3` / `5` / `6` | `STATUS` / `STOP` / `RELEASE` | `24 B` ticket | `FXO1` `192 B` (`STATUS`/`STOP`) or empty (`RELEASE`) |
| `4` | `READ` | `24 B` ticket + `<u32 off, u32 n>` | **`FXOR`** record stream (`128 B` record header + `K × (48 B seg_hdr + seg_bytes)`) |
| `7` | `FIND` | `16 B` nonce | `FXO1` `192 B` |

## Host CLI Reference

| Tool | Subcommands | Key Options & Environment Variables |
| --- | --- | --- |
| `host/ptp_client.py` | `hello`, `status`, `identity`, `echo`, `diagnostics`, `boot-perf`, `regions`, `read-region` | `--profile {auto,zr-c110,zr-c200,z9-c532,z9-c533,z63-c201}`, `--serial`, `--device-index`, `--detach-kernel-driver`, `--timeout` (up to `300 s`) |
| `host/ptp_rtos.py` | `registers`, `translate`, `read`, `write`, `dump`, `status`, `execute`, `shell`, `call`, `ack`, `cancel`, `recover`, `load-exec`, `bin-list`, `bin-free` | `--binary`, `--arg`, `--keep`, `--writable`, `--slot`, `--line`, `--timeout` |
| `host/ptp_linux.py` | `info`, `exec`, `shell`, `stat`, `get`, `put`, `maps`, `memory-read`, `memory-write` | `--agent <elf>`, `--timeout` |
| `host/ptp_observe.py` | `describe`, `probe64`, `snapshot`, `arm`, `find`, `status`, `stop`, `read`, `release` | `--segment ADDR:LEN` (repeatable `1..16`), `--allow-disconnect`, `--period-ms`, `--duration-ms` |
| `host/ptp_remote.py` | `--stdio --profile <target>` | Binary stdio proxy for SSH; client sets `FENESTRA_PTP_PROCESS_CONFIG` |

```sh
python host/ptp_client.py identity
python host/ptp_rtos.py registers
python host/ptp_rtos.py load-exec --binary build/my_probe.bin --arg 0x1 --arg 0x2
python host/ptp_observe.py snapshot --segment 0x401ff000:64
```

Turning `USB Debug` to `Off` in the Setup menu immediately revokes active USB, RTOS, Observation, and Linux debug sessions across all five supported targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`).

## Remote PTP over SSH

Configure SSH authentication separately and launch the binary stdio endpoint on the camera-connected host (do not allocate a PTY or print login banners to stdout):

```sh
python -u host/ptp_remote.py --stdio --profile z9-c533
```

Point `FENESTRA_PTP_PROCESS_CONFIG` on the client to a JSON argument-vector file:

```json
{
  "argv": ["ssh", "-T", "camera-host", "python3", "-u", "fenestra/host/ptp_remote.py", "--stdio", "--profile", "z9-c533"],
  "timeout_seconds": 30
}
```

The remote proxy does not listen on a public port, store credentials, reconnect automatically, or replay uncertain requests.

## Reporting problems

Include the source version (`1.0.0`), target profile and firmware SHA-256, exact command, `FXP2`/`FXC1` acknowledgement status, and failure stage (`core_stage` / `core_result`). Use schema descriptions, error codes, and synthetic reproductions; exclude raw firmware memory dumps, card contents, credentials, device serial numbers, and private host paths.
