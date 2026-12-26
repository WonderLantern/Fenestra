# Contributing and releases

## Licensing

Project code and documentation use [PolyForm Noncommercial License 1.0.0](../LICENSE) (`PolyForm-Noncommercial-1.0.0`), with the [commercial photography permission](../EXCEPTIONS.md). Submit original contributions only if you can grant them under those terms. Retain third-party license notices and establish compatibility before incorporating third-party code. The project license does not cover original camera firmware, keys, or vendor hardware documentation.

PolyForm Noncommercial License 1.0.0 is a noncommercial source-available license (not GPL and not OSI open source). It requires retaining the license terms/URL and `Required Notice:` lines, includes a patent license with a patent-defense termination clause, provides a 32-day first-violation cure window, and disclaims warranties and liability. The additional permission in `EXCEPTIONS.md` allows paid photography, commercial filmmaking, and internal business media production. It does not authorize selling covered software or modules, or providing paid flashing services to third parties. Independently authored modules remain subject to their authors' rights; a derivative `.wlm` module incorporating Fenestra project code remains governed by PolyForm Noncommercial License 1.0.0 and `EXCEPTIONS.md` with respect to that project code.

Unlike GPL, PolyForm Noncommercial License 1.0.0 does not impose copyleft/ShareAlike source-delivery obligations on recipients; the standard license text in `LICENSE` is unchanged, and the additional photography permission is provided separately in `EXCEPTIONS.md`. Prior copies distributed under earlier license terms retain the permissions granted with those copies, and relicensing historical contributions requires consent from the applicable rights holders.

## Submitting changes

Describe the problem, reproduction conditions, resulting behavior, and relevant validation in a pull request. Evaluate shared-core changes for ZR, Z9, and Z6III. Put platform differences in profiles or platform adapters. Modules should use existing services where possible. New interfaces need explicit versions, capability queries, ownership, error codes, concurrency rules, and interrupt-context requirements.

Update headers, packers, tests, and tutorials together when changing an interface or format. Use synthetic inputs in examples and tests. If reproduction requires original firmware, document its identity digest and local input steps without committing the firmware.

## Repository contents

Include project source, the SDK, module examples, maintained documentation, and necessary compatibility metadata. Keep original camera firmware images, NOR dumps, disassembly, device credentials, and generated original-instruction files local. Remove absolute workstation paths, device serial numbers, and private network details before submission. Camera paths such as `A:\FENESTRA` and operating-system API paths are interface definitions and must remain accurate.

## Preparing a release

1. Pin the source revision, run relevant tests, and confirm the target profiles and original firmware identities.
2. Create a source tree from an explicit file inventory, excluding `.git`, local inputs, build outputs, and caches.
3. Include LICENSE, EXCEPTIONS.md, NOTICE, and user documentation. Normalize tracked text files to LF (`\n`) line endings so Windows and Linux checkouts hash identically, then update `SOURCE-INVENTORY.json`.
4. Run `python -B verify_source.py --distribution`, then create the ZIP and SHA-256 file.
5. Read the archive back and compare its file list and bytes with the source tree.
6. Build and replay-verify AnyZCam `.zplugin` deliverables and `card/FENESTRA/` runtime bundles via `python fenestra.py dist` and `python fenestra.py zplugin-inspect`, then publish them with matching original-firmware SHA-256 identities, [AnyZCam installation instructions](anyzcam.md), and compatibility limits. Include the corresponding project source alongside executable release artifacts as part of the project release process.

Release notes should explain supported models, feature changes, downloads, usage, and compatibility limits. Keep development journals and internal test records outside release materials. A later license change does not automatically revoke permissions already granted for earlier copies.
