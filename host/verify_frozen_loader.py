#!/usr/bin/env python3
"""Verify Frozen Card Loader immutability, size budget, zero .data/.bss, and zero SIMD/FP.

Layer-1 Hard Invariants (zero firmware required):
  1. The 4 Frozen Card Loader C files (card_boot_entry.c, card_boot_native.c,
     card_payload.c, memory.c) match their pinned SHA-256 baseline unless
     --allow-loader-change is explicitly passed.
  2. Their 20-header transitive closure matches baseline; if any closure header
     changed, a full AArch64 freestanding compile/link check is MANDATORY.
  3. Zero-firmware synthetic AArch64 build (exact host/build_card_loader.py
     flags: clang -Oz -flto -moutline -mgeneral-regs-only -mstrict-align) proves:
       - entry == 0x401fd000
       - 0 < loader_bytes <= max_bytes (default 8,192 B; 96-152 B headroom)
       - SIZEOF(.data) + SIZEOF(.bss) == 0 (enforced by linker script)
       - 0 SIMD/FP registers or instructions in llvm-objdump disassembly
  4. Optional --compare-git-ref <rev> compiles BOTH <rev> and current tree with
     the same local clang/ld.lld to prove 100% byte-identical loader_sha256
     across header-only edits (e.g., Wave 7A, C3, C5) with zero firmware needed.
  5. Optional --firmware TARGET=PATH builds real loader zplugins via
     host/build_card_loader.py into --work-dir and optionally compares against
     --reference-manifest for exact release loader_sha256 byte-identity.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


FROZEN_LOADER_C_FILES = (
    "src/card_boot_entry.c",
    "src/card_boot_native.c",
    "src/card_payload.c",
    "src/memory.c",
)

LOADER_ADDR = 0x401FD000
CONTROL_ADDR = 0x401FF000
DEFAULT_MAX_BYTES = CONTROL_ADDR - LOADER_ADDR  # 8192

# Disassembly detector for accidental AArch64 FP/NEON/SVE codegen
NON_FP_MNEMONICS = frozenset({"at", "dc", "ic", "tlbi", "mrs", "msr", "sys", "sysl", "hint", "b", "bl", "br", "blr", "cbz", "cbnz", "tbz", "tbnz"})
SIMD_FP_REG_RE = re.compile(
    r"(?:^|[\s,{])(?:[vqdshb](?:3[01]|[12][0-9]|[0-9])(?:\.\d+[bhsdq]|\[\d+\])?|z(?:3[01]|[12][0-9]|[0-9])\.\w+|p(?:1[0-5]|[0-9])(?:/[zm]|\.\w+)?)(?=$|[\s,\]!}])",
    re.I,
)
SIMD_FP_MNEMONIC_RE = re.compile(
    r"^(?:f[a-z0-9]+|scvtf|ucvtf|fcvtz[su]|ld[1-4]r?|st[1-4]|dup|ins|umov|smov|cnt|tbl|tbx|ushl|sshl|ext|zip[12]|uzp[12]|trn[12]|pmul[l]?|aes[deim]+|sha(?:1|256|512)[a-z0-9]*)$",
    re.I,
)


def detect_simd_fp_lines(disasm: str) -> list[str]:
    """Return any disassembled instruction lines using AArch64 FP/NEON/SVE mnemonics or registers."""
    hits: list[str] = []
    for ln in disasm.splitlines():
        m = re.match(r"^\s*[0-9a-f]+:\s+[0-9a-f]{8}\s+(\S+)(?:\s+(.*))?$", ln)
        if not m:
            continue
        mnem = m.group(1).lower()
        ops = (m.group(2) or "").split("//", 1)[0].strip()
        if mnem.startswith("b.") or mnem in NON_FP_MNEMONICS:
            continue
        if SIMD_FP_MNEMONIC_RE.match(mnem) or SIMD_FP_REG_RE.search(ops):
            hits.append(ln.strip())
    return hits


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def default_repo_root() -> Path:
    cand = Path(__file__).resolve().parents[1]
    if (cand / "include").is_dir() and (cand / "src").is_dir():
        return cand
    return Path.cwd()


def resolve_temp_base(work_dir: Path | None) -> Path:
    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        return work_dir
    for env_key in ("FENESTRA_TMP_DIR", "TMPDIR", "TEMP", "TMP"):
        val = os.environ.get(env_key)
        if val:
            p = Path(val)
            p.mkdir(parents=True, exist_ok=True)
            return p
    return Path(tempfile.gettempdir())


def run_cmd(cmd: list[str], *, cwd: Path, timeout: int = 120) -> str:
    res = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"command failed (rc={res.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
        )
    return res.stdout


def write_synthetic_profile(out: Path) -> Path:
    """Emit deterministic synthetic card_boot_profile.h + boot_trampoline.S (no firmware)."""
    macros = (
        "#include <stdint.h>\n"
        "#define FX_BOOT_DELAY 0x40210000\n"
        "#define FX_BOOT_TASK_CREATE 0x40210040\n"
        "#define FX_BOOT_TASK_RESUME 0x40210080\n"
        "#define FX_BOOT_ALLOCATE 0x402100c0\n"
        "#define FX_BOOT_FREE 0x40210100\n"
        "#define FX_BOOT_OPEN 0x40210140\n"
        "#define FX_BOOT_READ 0x40210180\n"
        "#define FX_BOOT_CLOSE 0x402101c0\n"
        "#define FX_BOOT_MAP 0x40210200\n"
        "#define FX_BOOT_UNMAP 0x40210240\n"
        "#define FX_BOOT_ATTRIBUTES 0x40210280\n"
        "#define FX_BOOT_CTX_MAP 0x402102c0\n"
        "#define FX_BOOT_CTX_UNMAP 0x40210300\n"
        "#define FX_BOOT_CTX_PROTECT 0x40210340\n"
        "#define FX_BOOT_CTX_ATTRIBUTES 0x40210380\n"
        "#define FX_BOOT_INVALIDATE_ALL 0x402103c0\n"
        "#define FX_BOOT_CREATE_2ND 0x101\n"
        "#define FX_BOOT_INIT_2ND 0x102\n"
        "#define FX_BOOT_ALL_APP_READY 0x103\n"
        "#define FX_BOOT_APP_READY_SYNC 0x104\n"
        "#define FX_BOOT_APP_READY 0x105\n"
        "#define FX_BOOT_SHUTDOWN 0x106\n"
        "#define FX_BOOT_CARD_MOUNT 0x107\n"
        "#define FX_BOOT_POWER_ON 0x108\n"
        "#define FX_BOOT_CARD_INSERT 0x109\n"
        "#define FX_BOOT_CARD_MOUNT_ERR 0x10a\n"
        "#define FX_BOOT_DRIVE_INDEX 0x40210400\n"
        "#define FX_BOOT_DRIVE_STATUS 0x40210440\n"
        "#define FX_BOOT_SYSC_LOCK 0x40210480\n"
        "#define FX_BOOT_SYSC_UNLOCK 0x402104c0\n"
        "#define FX_BOOT_SYSC_LOCK_OBJ UINT64_C(0xa0343e160)\n"
        "#define FX_BOOT_MMU_CONTEXT 0x40300000\n"
        "#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)\n"
        "#define FX_BOOT_DDR_MAX UINT64_C(0xa80000000)\n"
        "#define FX_BOOT_DRIVE 'A'\n"
        '#define FX_BOOT_TARGET "P_000000"\n'
        '#define FX_BOOT_PAYLOAD_PATH "A:\\\\FENESTRA\\\\BOOT.BIN"\n'
        "static const uint8_t fx_boot_application_sha[32] = {"
        + ",".join(str(i) for i in range(32))
        + "};\n"
    )
    (out / "card_boot_profile.h").write_text(macros, encoding="ascii", newline="\n")
    tramp = out / "boot_trampoline.S"
    tramp.write_text(
        '.section .text.card_boot_entry,"ax",%progbits\n'
        ".global fx_card_boot_entry\n"
        "fx_card_boot_entry:\n"
        "b fx_card_boot_dispatch\n"
        ".text\n"
        ".global fx_card_boot_original\n"
        "fx_card_boot_original:\n"
        ".inst 0xa9bf7bfd\n"
        "b fx_card_boot_continue\n",
        encoding="ascii",
        newline="\n",
    )
    return tramp


def compile_synthetic_loader(src_root: Path, out: Path, *, max_bytes: int, timeout: int = 120) -> dict:
    tools = {name: shutil.which(name) for name in ("clang", "ld.lld", "llvm-objcopy", "llvm-nm", "llvm-objdump")}
    missing = [k for k, v in tools.items() if not v]
    if missing:
        raise RuntimeError(f"missing required LLVM tools: {', '.join(missing)}")

    out.mkdir(parents=True, exist_ok=True)
    tramp = write_synthetic_profile(out)
    sources = [src_root / rel for rel in FROZEN_LOADER_C_FILES]
    objects: list[Path] = []
    c_flags = [
        "-std=c11", "-Oz", "-flto", "-moutline",
        "-Wall", "-Wextra", "-Werror", "-Wconversion", "-Wshadow",
        "-DFX_FREESTANDING=1", "-DFX_RAM_TINY=1", "-ffreestanding", "-fno-builtin",
        "-mgeneral-regs-only", "-mstrict-align", "-fno-stack-protector",
        "-fno-asynchronous-unwind-tables", "-ffunction-sections", "-fdata-sections",
    ]
    for src in (*sources, tramp):
        obj = out / (src.stem + ".o")
        flags = c_flags if src.suffix == ".c" else []
        run_cmd(
            [
                tools["clang"], "--target=aarch64-none-elf", *flags,
                "-I", str(src_root / "include"), "-I", str(out),
                "-c", str(src), "-o", str(obj),
            ],
            cwd=src_root,
            timeout=timeout,
        )
        objects.append(obj)

    script = out / "bootstrap.ld"
    script.write_text(
        "ENTRY(fx_card_boot_entry)\n"
        "SECTIONS {\n"
        f"  . = {LOADER_ADDR:#x};\n"
        "  .text : { KEEP(*(.text.card_boot_entry)) *(.text*) }\n"
        "  .rodata : { *(.rodata*) }\n"
        "  .data : { *(.data*) }\n"
        "  .bss : { *(.bss*) *(COMMON) }\n"
        f'  ASSERT(. <= {CONTROL_ADDR:#x}, "loader exceeds its reservation")\n'
        '  ASSERT(SIZEOF(.data) + SIZEOF(.bss) == 0, "loader needs initialized storage")\n'
        "  /DISCARD/ : { *(.comment) *(.eh_frame*) *(.note*) }\n"
        "}\n",
        encoding="ascii",
        newline="\n",
    )
    elf = out / "bootstrap.elf"
    binary = out / "bootstrap.bin"
    run_cmd(
        [
            tools["ld.lld"], "-m", "aarch64elf", "-T", str(script),
            "--no-undefined", "--gc-sections",
            "--defsym=fx_card_boot_continue=0x40200004",
            *(str(o) for o in objects),
            "-o", str(elf),
        ],
        cwd=src_root,
        timeout=timeout,
    )
    run_cmd([tools["llvm-objcopy"], "-O", "binary", str(elf), str(binary)], cwd=src_root, timeout=timeout)

    nm_out = run_cmd([tools["llvm-nm"], "--defined-only", str(elf)], cwd=src_root, timeout=timeout)
    entries = [int(ln.split()[0], 16) for ln in nm_out.splitlines() if ln.endswith(" fx_card_boot_entry")]
    if len(entries) != 1 or entries[0] != LOADER_ADDR:
        raise RuntimeError(f"unexpected fx_card_boot_entry address: {entries}")

    image = binary.read_bytes()
    if not (0 < len(image) <= max_bytes):
        raise RuntimeError(f"loader size {len(image)} B exceeds limit {max_bytes} B")

    # Verify zero SIMD/FP instructions across all disassembled instructions
    disasm = run_cmd([tools["llvm-objdump"], "-d", str(elf)], cwd=src_root, timeout=timeout)
    simd_hits = detect_simd_fp_lines(disasm)
    if simd_hits:
        raise RuntimeError(f"detected {len(simd_hits)} SIMD/FP instruction(s) in loader: {simd_hits[:5]}")

    return {
        "loader_bytes": len(image),
        "loader_capacity": CONTROL_ADDR - LOADER_ADDR,
        "headroom_bytes": (CONTROL_ADDR - LOADER_ADDR) - len(image),
        "entry": hex(entries[0]),
        "data_bss_bytes": 0,
        "simd_fp_instructions": 0,
        "loader_sha256": sha256_bytes(image),
    }


def export_git_ref_tree(repo: Path, ref: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "-C", str(repo), "archive", ref, "include", "src"],
        capture_output=True,
        check=True,
    )
    import io
    import tarfile

    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        tf.extractall(path=dest)


def check_static_locks(repo: Path, baseline: dict) -> tuple[list[str], list[str]]:
    c_diffs: list[str] = []
    closure_diffs: list[str] = []
    for rel, exp in baseline.get("frozen_loader_c_sha256", {}).items():
        p = repo / rel
        act = sha256_bytes(p.read_bytes()) if p.is_file() else "MISSING"
        if act != exp:
            c_diffs.append(f"{rel}: {act} != {exp}")
    for rel, exp in baseline.get("frozen_loader_closure_sha256", {}).items():
        p = repo / rel
        act = sha256_bytes(p.read_bytes()) if p.is_file() else "MISSING"
        if act != exp:
            closure_diffs.append(f"{rel}: {act} != {exp}")
    return c_diffs, closure_diffs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify Frozen Card Loader invariants & byte-identity.")
    ap.add_argument("--repo", type=Path, default=default_repo_root(), help="Path to Fenestra repository root.")
    ap.add_argument(
        "--baseline",
        type=Path,
        default=Path(__file__).resolve().parent / "architecture_baseline.json",
        help="Path to architecture_baseline.json.",
    )
    ap.add_argument("--work-dir", type=Path, default=None, help="Temp work directory (must not be inside repo).")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="Max loader bytes (default 8192).")
    ap.add_argument("--static-only", action="store_true", help="Skip synthetic AArch64 compile when closure is unchanged.")
    ap.add_argument("--allow-loader-change", action="store_true", help="Allow edits to the 4 frozen loader .c files.")
    ap.add_argument("--allow-closure-change", action="store_true", help="Allow edits to the 20 closure headers (triggers mandatory build).")
    ap.add_argument("--compare-git-ref", type=str, default=None, help="Git ref to prove byte-identical synthetic loader_sha256 against.")
    ap.add_argument("--firmware", action="append", default=[], metavar="TARGET=PATH", help="Optional real firmware build verification.")
    ap.add_argument("--reference-manifest", type=Path, default=None, help="Optional dist manifest.json to check exact loader_sha256.")
    ap.add_argument("--json-out", type=Path, default=None, help="Optional JSON report output path.")
    args = ap.parse_args(argv)

    repo = args.repo.resolve()
    if not args.baseline.is_file():
        print(f"ERROR: baseline not found: {args.baseline}", file=sys.stderr)
        return 2
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))

    c_diffs, closure_diffs = check_static_locks(repo, baseline)
    errors: list[str] = []
    if c_diffs and not args.allow_loader_change:
        for d in c_diffs:
            errors.append(f"frozen loader .c modified: {d}")
    if closure_diffs and not args.allow_closure_change:
        for d in closure_diffs:
            errors.append(f"loader closure header modified (pass --allow-closure-change + verify byte-identity): {d}")

    report: dict = {
        "status": "PENDING",
        "frozen_c_diffs": c_diffs,
        "closure_header_diffs": closure_diffs,
        "synthetic_build": None,
        "git_ref_comparison": None,
        "firmware_builds": [],
        "errors": errors,
    }

    if errors:
        report["status"] = "FAIL"
        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"FROZEN LOADER FAIL: {len(errors)} static lock error(s)")
        for e in errors:
            print(f"  {e}")
        return 1

    need_build = (not args.static_only) or bool(closure_diffs) or bool(args.compare_git_ref) or bool(args.firmware)
    if need_build:
        tmp_base = resolve_temp_base(args.work_dir)
        run_dir = Path(tempfile.mkdtemp(prefix="fx-loader-verify-", dir=str(tmp_base)))
        try:
            if not args.static_only or closure_diffs or args.compare_git_ref:
                cur_res = compile_synthetic_loader(repo, run_dir / "current", max_bytes=args.max_bytes)
                report["synthetic_build"] = cur_res
                if args.compare_git_ref:
                    ref_src = run_dir / "ref_src"
                    export_git_ref_tree(repo, args.compare_git_ref, ref_src)
                    ref_res = compile_synthetic_loader(ref_src, run_dir / "ref_build", max_bytes=args.max_bytes)
                    identical = cur_res["loader_sha256"] == ref_res["loader_sha256"]
                    report["git_ref_comparison"] = {
                        "ref": args.compare_git_ref,
                        "ref_sha256": ref_res["loader_sha256"],
                        "current_sha256": cur_res["loader_sha256"],
                        "byte_identical": identical,
                    }
                    if not identical:
                        errors.append(
                            f"loader_sha256 diverged vs {args.compare_git_ref}: "
                            f"{cur_res['loader_sha256']} != {ref_res['loader_sha256']}"
                        )

            if args.firmware:
                ref_shas: dict[str, str] = {}
                if args.reference_manifest and args.reference_manifest.is_file():
                    mdata = json.loads(args.reference_manifest.read_text(encoding="utf-8"))
                    targets_obj = mdata.get("targets")
                    if isinstance(targets_obj, dict):
                        for tname, entry in targets_obj.items():
                            if isinstance(entry, dict) and "loader_sha256" in entry:
                                ref_shas[tname] = entry["loader_sha256"]
                    for entry in mdata.get("plugins", []):
                        if isinstance(entry, dict) and entry.get("kind") == "card-loader":
                            tname = entry.get("target")
                            if tname and "loader_sha256" in entry:
                                ref_shas[tname] = entry["loader_sha256"]
                sys.path.insert(0, str(repo / "host"))
                import build_card_loader  # type: ignore

                for spec in args.firmware:
                    if "=" not in spec:
                        errors.append(f"invalid --firmware spec (expected TARGET=PATH): {spec}")
                        continue
                    tname, fw_path = spec.split("=", 1)
                    out_t = run_dir / f"fw-{tname}"
                    rep = build_card_loader.build(tname, Path(fw_path), out_t, overwrite=True)
                    fw_entry = {
                        "target": tname,
                        "loader_bytes": rep["loader_bytes"],
                        "headroom_bytes": rep["loader_headroom_bytes"],
                        "loader_sha256": rep["loader_sha256"],
                    }
                    if rep["loader_bytes"] > args.max_bytes:
                        errors.append(f"{tname}: loader_bytes {rep['loader_bytes']} > {args.max_bytes}")
                    if tname in ref_shas:
                        fw_entry["ref_sha256"] = ref_shas[tname]
                        fw_entry["byte_identical"] = rep["loader_sha256"] == ref_shas[tname]
                        if not fw_entry["byte_identical"]:
                            errors.append(f"{tname}: loader_sha256 mismatch vs reference manifest")
                    report["firmware_builds"].append(fw_entry)
        except Exception as exc:
            errors.append(str(exc))
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    report["status"] = "FAIL" if errors else "PASS"
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")

    if errors:
        print(f"FROZEN LOADER FAIL: {len(errors)} error(s)")
        for e in errors:
            print(f"  {e}")
        return 1

    sb = report["synthetic_build"]
    if sb:
        cmp_note = ""
        if report["git_ref_comparison"]:
            cmp_note = f" ref_match={report['git_ref_comparison']['byte_identical']}"
        print(
            f"FROZEN LOADER PASS: bytes={sb['loader_bytes']}/{sb['loader_capacity']} "
            f"headroom={sb['headroom_bytes']}B data_bss=0 simd_fp=0 "
            f"sha256={sb['loader_sha256'][:16]}...{cmp_note}"
        )
    else:
        print("FROZEN LOADER PASS (static lock: 4 .c files + 20 closure headers unchanged)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
