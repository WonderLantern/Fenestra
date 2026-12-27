# USB/PTP and native debugging

## Connection and identity

Start the camera normally and enable `USB Debug` in the Fenestra menu. `USB Debug` is **decoupled from module activation** with full 9/9 PTP capability parity (`FX_PTP_CAPABILITIES = 511u`) across all 5 supported EXPEED 7 targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`) — it can be toggled on and polled by the persistent Core port worker even when `Enable` is `Off` or the camera is in `Safe mode` (`B_<TAG6>.FLG`). Host tools use native PTP vendor operations. No external root-shell utility or replacement Windows camera driver is required. Importing a Python module does not open a device; an explicit CLI command establishes the connection.

Windows uses WPD (64 KiB chunks, deterministic multi-camera selection via `WpdPtp.select_match`); Linux and macOS (`darwin`) use PyUSB/libusb. Install `requirements-host.txt`. On Windows, COM type libraries are loaded from the system directory and generated caches go under the source tree's `build/` directory. Linux/macOS require USB device access permissions; pass `--serial <serial>` or `--device-index <N>` (or set `FENESTRA_PTP_SERIAL` / `FENESTRA_PTP_DEVICE_INDEX`) when multiple cameras are connected. Kernel drivers are not detached automatically unless explicitly requested via `--detach-kernel-driver` / `FENESTRA_PTP_DETACH_KERNEL_DRIVER=1`.

Set `FENESTRA_PTP_PROFILE` to `zr-c110`, `z9-c532`, `z63-c201` or `auto`. The client checks the connected camera's model and firmware before establishing an FXP2 session.

```sh
python host/ptp_client.py --help
python host/ptp_rtos.py --help
python host/ptp_linux.py --help
```

## FXP2 requests

HELLO, SUBMIT, FETCH and CONTROL use operations `0x95e0` through `0x95e3`, respectively. Requests carry session, sequence, operation, length and CRC fields. A client has one request in flight. If submission succeeds but acknowledgement is lost, retain its identity: retrying a non-idempotent native operation may execute it twice.

A disconnect or mismatched reply can leave execution status unknown. Query retained status or follow the applicable recovery procedure. Cancellation does not undo effects already performed. Confirm worker completion before reusing its resources.

## RTOS

`host/ptp_rtos.py` supports registers, address translation, memory reads and writes (using natural-width volatile 64/32/16/8-bit accesses when aligned so 32/64-bit MMIO registers keep their bus width), dumps, native execution (`op = 5`, extended `op = 11` `FX_RTOS_OP_CALL_EXT` carrying a 560-byte `FxNativeCallFrame` with `stack_bytes <= 256`, SIMD/FP vectors gated by `CPACR_EL1` bit 20, and 128-bit returns, plus `op = 12` `FX_RTOS_OP_CALL_EXT_RESULT` returning the 80-byte `x0`/`x1`/`q0..q3` result), shell/call operations, worker recovery (`op = 10` `FX_RTOS_OP_RECOVER`), and job management. Consult `--help` for arguments. Addresses accept hexadecimal notation. `fx_rtos_read` and `fx_rtos_debug` probe each 4 KiB page via `fx_translation_probe()` before dereferencing, returning `FX_PTP_ARGUMENT` cleanly on unmapped pages instead of faulting EL1. Camera-side PTP polling adapts from `10 ms` idle down to `1 ms` during active bursts. Base `FxPtp` buffers default to `1024 B`, and ports can attach extended buffers up to `256 KiB` (`FX_PTP_MAX_PAYLOAD = 262144`) via `fx_ptp_attach_buffers()`; `host/ptp_client.py` honors the negotiated `payload_limit` (`1024..262144 B`) for echo and `read_region`, validates region descriptors up to `64 MiB` (`package`) / `128 MiB` (`module-image`), supports configurable timeouts up to `300 s`, and uses adaptive fetch backoff (`2 ms → 25 ms`). Output buffers hold `64 KiB` (`FX_RTOS_OUTPUT = 65536`) and command lines accept up to `2048 B` (`FX_RTOS_COMMAND_BYTES`).

```sh
python host/ptp_rtos.py registers
python host/ptp_rtos.py status
python host/ptp_rtos.py execute --line "echo Fenestra"
python host/ptp_rtos.py load-exec --binary build/my_probe.bin --arg 0x1 --arg 0x2
python host/ptp_rtos.py bin-list
python host/ptp_rtos.py bin-free --slot 0
```

### Programmable USB Debug binary loader (`op = 9`), recovery (`op = 10`), and extended calls (`op = 11` / `12`)

To keep camera Ports completely generic and thin (`<= 24 KiB` under `FxCorePort` v4, with zero model-specific capture/trace hooks compiled into Ports), all legacy camera-specific sensor/event/frame trace hooks have been removed. Instead, PTP query `7` (`FX_PTP_RTOS_MONITOR`) exposes a 16-slot executable binary loader (`op = 9`, advertised by capability bit `6` / `0x40` in `FXT1`, `FX_RTOS_BIN_SLOTS = 16`, `max_bytes = 16 MiB` per slot) across all 5 supported targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`), alongside `op = 10` (`FX_RTOS_OP_RECOVER`, which clears a timed-out/expired job once `worker_busy == 0` so the monitor recovers without rebooting), `op = 11` (`FX_RTOS_OP_CALL_EXT`, executing a 560-byte `FxNativeCallFrame` with `stack_bytes <= 256` via `fx_native_aapcs64_ext(..., NULL, 0u)` to preserve `sizeof(FxRtos)` ABI, checking `CPACR_EL1` bit 20 before SIMD calls and setting `phase = FX_RTOS_REVOKED` with `rejected = 1` and `closed = 0` without calling the target when disabled — so `fx_rtos_quiesced()` stays true and power-off shutdown does not stall or trip Safe mode, while new debug jobs still require explicit `op = 10` recovery), and `op = 12` (`FX_RTOS_OP_CALL_EXT_RESULT`, returning the 80-byte `x0`/`x1`/`q0..q3` result once `phase == FX_RTOS_DONE`):

- `subop = 0` (`INFO`): returns slot count (`16`), max size (`16 MiB`), page size, active count, and per-slot address/span/bytes/state (`0` `empty`, `1` `rw`, `2` `rx`, `3` `dirty`).
- `subop = 1` (`ALLOC`): refuses with `FX_PTP_BUSY` when the RTOS debug state is `closed`/revoked; allocates `span + 4096` bytes to page-isolate the 4 KiB-aligned `[aligned, aligned + span)` region (`bytes <= 16 MiB`) from neighboring stock heap metadata, and checks that every 4 KiB page in `span` is writable (`(attr & 1) == 0`) and shares uniform base MMU attributes before recording `orig_attr`. Upload binary chunks with standard `op = 3` (`write`), automatically chunked to the negotiated PTP payload limit.
- `subop = 2` (`PREPARE`): refuses with `FX_PTP_BUSY` while any debug job is running or `closed`/revoked; optionally verifies IEEE CRC-32 (`flags & 1`), updates all SMP MMU roots under `fx_native_mmu_lock` to RX (default) or RWX (`flags & 2`), invalidates TLBs, cleans D-cache (`dc cvau`), and executes `dsb ish; ic ialluis; dsb ish; isb`. If `mmu_protect` fails partway through pages or SMP MMU roots, the slot transitions to `dirty` (`3`) and TLBs are invalidated so callers do not execute a half-protected region and `FREE` is forced to restore `orig_attr` before releasing heap memory.
- `subop = 3` (`FREE`): refuses with `FX_PTP_BUSY` while any debug job is queued/running or `closed`/revoked; for `rx` and `dirty` slots, restores `orig_attr` across all SMP MMU roots and invalidates TLBs before returning memory to the heap, marking the slot `dirty` and retaining it if attribute restoration fails (never returning read-only/executable pages to the stock heap).

`host/ptp_rtos.py load-exec` wraps `ALLOC` → chunked upload → `PREPARE` (with mandatory CRC-32 check) → `submit_call` on the dedicated RTOS worker task (capturing `printf` output up to `64 KiB`) → `acknowledge` → `FREE` (pass `--keep` to leave a resident helper loaded across repeated `call` invocations, or `--writable` for self-contained RWX globals). Pre-submit failures (upload, CRC mismatch, or `PREPARE` error) trigger automatic `bin_free(slot)`; post-submit timeouts or disconnects leave the job, output, and slot retained until inspected/recovered (`op = 10`) and freed by the caller.

**Lifetime and serialization contract (`op = 9`):** all PTP requests execute serially on the single polling owner (`fx_ptp_poll()`). Slots are intentionally **not** auto-freed on PTP session disconnect or `fx_rtos_revoke()`, so pages potentially referenced by a revoked worker task or resident helper stay mapped until reboot or an explicit post-quiesce `FREE`. Because `op = 9` runs arbitrary privileged EL1 machine code (equivalent to `op = 3` write + `op = 5 kind = 1` / `op = 11` call + `op = 12` result fetch), firmware cannot detect hooks, saved callbacks, or background tasks spawned inside an uploaded binary; callers loading code that outlives its entry return **must** pass `--keep` and leave the slot allocated until those callbacks/tasks have stopped or the camera reboots.

MMIO reads can have device side effects. Native calls require the correct ABI, execution context, locks and object lifetime. Debug privileges do not establish a boundary that prevents Flash writes. Turning `USB Debug` to `Off` in the Setup menu immediately revokes active USB/Linux debug sessions on ZR, Z9, and Z6III.

## Linux bridge and agent

The Linux shared-memory bridge (`include/fenestra_native_linux.h`, `src/native_linux.c`) allocates a `128 KiB` `FXL3` self-describing shared window (`FX_LINUX_SHARED_BYTES = 131072`, `req_off = 4096`, `res_off = 69632`, `status_off = 128`, `slot_cap = 61432 B`, plus a `64 KiB` `FX_USB_LOG` ring) and supports fast binary staging (`op = 8`, up to `16 MiB` with IEEE CRC-32 verification + `op = 7 stage = 4` `dd if=/dev/oscom_memhelper` bootstrap, replacing slow hex-echo staging while keeping legacy fallback). The agent source is `linux/fenestra_agent.c` (`LIMIT = 65536 B`, `JOBS = 16`, `FILES = 32`, `RING = 131072 B`, `MAX_ARGV = 128`, `3600 s` job timeout, adaptive `50 us → 2 ms` poll, configurable `FX_AGENT_HEARTBEAT_MS`, compatible with both legacy `FXL2` and `128 KiB` `FXL3` shared headers); the source archive does not contain a compiled agent. Build it with an AArch64 Linux toolchain capable of static linking:

```sh
python host/build_linux_agent.py --cc aarch64-linux-gnu-gcc --output-dir build/linux-agent
python host/ptp_linux.py --agent build/linux-agent/fenestra-agent info
python host/ptp_linux.py --agent build/linux-agent/fenestra-agent exec -- /bin/uname -a
```

Run the builder in Linux or supply an available cross-compiler. It does not select a WSL distribution, container or remote host. Bootstrap checks that `/tmp` is tmpfs before creating a directory there. Access is limited by the native process's UID/GID. The agent provides shell, exec, file and process-memory access under those permissions. Once a direct child exits and is reaped (`j->done`), `JOB_CLOSE` closes any remaining inherited pipe descriptors (e.g. held by a background grandchild) so job slots cannot wedge. Ordinary raw `sh` commands that do not reference `memhelper`, `/dev/mem`, or the shared memory window quiesce cleanly on revoke.

## Observation and telemetry

`host/ptp_observe.py` implements the Core read-only observation protocol (`FX_PTP_OBSERVATION`, `src/observation.c`) and honors the negotiated `client.payload_limit` (`256 KiB` live slab attached automatically on `USB Debug` enable with `1 KiB` OOM fallback and clean detach on disable). All 5 supported EXPEED 7 targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`) expose `FX_PTP_OBSERVATION` (`512 KiB` ring buffer, `256` records, `300 s` max duration, `maximum_hz = 10` (`period_ms >= 100`), circular `128`-slot nonce ring removing the 128-job reboot cap, built-in `FX_OBS_DESCRIBE`, and generic Template 2 (`FX_OBS_TEMPLATE_CUSTOM`, up to `16` read-only segments per record) with `zr-c110` / `zr-c200` also supplying a pure-data Template 1 (`FX_OBS_TEMPLATE_FIXED`) profile via `FxPortObservationProfile`). Core's framed serial debug protocol (`include/fenestra_debug.h`) supports `1024 B` payloads and `64 × 128 B` target-neutral logs. Query firmware capabilities and schema versions first; target-specific capture or sensor pipelines belong in external `.wlm` modules rather than camera Ports.

Interpret pixel data together with dimensions, stride, packing, source address space, lease lifetime and first-fault information. A recorded format or buffer address alone does not establish sensor ADC depth or complete-frame capture.

## Remote PTP over SSH

Install matching host files and dependencies on the computer connected to the camera, then verify local PTP access. Configure SSH authentication separately. The remote endpoint is:

```sh
python -u host/ptp_remote.py --stdio --profile z9-c532
```

The stdio channel carries binary data. Do not allocate a terminal or write login messages to stdout. On the client, provide an argument-vector configuration such as:

```json
{
  "argv": ["ssh", "-T", "camera-host", "python3", "-u", "fenestra/host/ptp_remote.py", "--stdio", "--profile", "z9-c532"],
  "timeout_seconds": 30
}
```

`camera-host` is an example SSH alias and `fenestra/` is an example deployment directory. Set `FENESTRA_PTP_PROCESS_CONFIG` to the configuration file to route ordinary PTP commands through the subprocess transport. The tools do not listen on a public port, create SSH credentials, reconnect automatically or replay requests with uncertain outcomes. Network and camera-job timeouts are separate settings.

## Reporting problems

Include the source version, firmware SHA-256, profile, command, acknowledgement status and failure stage. Use schema descriptions, error codes and synthetic reproductions. Exclude raw memory, card contents, credentials, device serial numbers and personal host paths.
