# Contributing and releases

## Licensing

Project code and documentation use [PolyForm Noncommercial License 1.0.0](../LICENSE) (`PolyForm-Noncommercial-1.0.0`), with the [commercial photography permission](../EXCEPTIONS.md). Submit original contributions only if you can grant them under those terms. Retain third-party license notices and verify alignment between `NOTICE` (`Copyright (c) 2026 Xizhe Wang and the Fenestra contributors`), `LICENSE`, `EXCEPTIONS.md`, and `include/fenestra_about.h`. The project license does not cover original camera firmware, keys, or vendor hardware documentation.

PolyForm Noncommercial License 1.0.0 is a noncommercial source-available license (not GPL and not OSI open source). It requires retaining the license terms/URL and `Required Notice:` lines, includes a patent license with a patent-defense termination clause, provides a 32-day first-violation cure window, and disclaims warranties and liability. The additional permission in `EXCEPTIONS.md` allows paid photography, commercial filmmaking, and internal business media production. It does not authorize selling covered software or modules, or providing paid flashing services to third parties. Independently authored modules remain subject to their authors' rights; a derivative `.wlm` module incorporating Fenestra project code remains governed by PolyForm Noncommercial License 1.0.0 and `EXCEPTIONS.md` with respect to that project code.

## Submitting changes

Describe the problem, reproduction conditions, resulting behavior, and verification scope in a pull request. Evaluate shared-core changes across all five supported EXPEED 7 targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, and `z63-c201`). Put platform differences strictly in declarative `targets/<target>.json` profiles and thin pure-data Ports (`<= 24 KiB`, `<= 25` Core IAT imports, `0` Core C functions). Review [Engineering lessons and permanent invariants](engineering-lessons.md) before modifying concurrency, MMU, loader, or ABI code.

Update headers, packers, tests, and documentation together when changing an interface or format (and run `tests/test_docs_ground_truth_sync.py` to prevent doc drift). Use synthetic inputs in examples and tests; keep original firmware images local.

## Repository contents

Include project source, the standalone SDK, module examples, maintained documentation (including `docs/engineering-lessons.md`), and declarative `targets/*.json` metadata. Keep original camera firmware images, NOR dumps, disassembly, device credentials, and generated original-instruction `.inc` files local. Remove absolute workstation paths, device serial numbers, and private network details before submission. Camera paths such as `A:\FENESTRA` and OS API paths are interface definitions and must remain accurate.

## Preparing a release

1. Pin the source revision, confirm all five target profiles (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) and stock firmware SHA-256 digests, and verify `NOTICE` matches `include/fenestra_about.h`.
2. Normalize tracked text files to LF (`\n`) line endings so Windows and Linux checkouts hash identically, then update `SOURCE-INVENTORY.json`.
3. Run all mandatory release gates:
   - `python -B verify_source.py --distribution`
   - `python -B host/verify_frozen_loader.py`
   - `python -B host/verify_architecture_boundaries.py --ratchet-check --core-elf <main.elf> --port-pair <P_*.BIN>:<port.elf>` (all 5 thin Ports)
   - `python -B host/verify_target_rom_contracts.py --require-all-targets --firmware ...` (`5/5 OK`)
   - `python -B fenestra.py verify --strict --with-mutants --with-auto-mutants --with-chaos --firmware-dir <inputs>`
   - `python -B -m unittest tests/test_docs_ground_truth_sync.py`
4. Create a clean source archive (`git archive HEAD`) excluding `.git`, local inputs, build outputs, and caches, extract it to a fresh directory, and re-verify `verify_source.py --distribution`.
5. Build and replay-verify AnyZCam `.zplugin` deliverables and `card/FENESTRA/` runtime bundles via `python fenestra.py dist` and `python fenestra.py zplugin-inspect` across all five targets, publishing them with matching stock-firmware SHA-256 identities, [AnyZCam installation instructions](anyzcam.md), and an honest hardware qualification statement (`physical_qualified: false` until qualified on target camera hardware).

Release notes should explain supported models, feature changes, downloads, usage, and compatibility limits. Keep development journals and internal scratch records outside release materials.
