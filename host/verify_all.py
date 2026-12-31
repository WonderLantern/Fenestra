#!/usr/bin/env python3
"""Unified multi-tier verification runner for Fenestra (`fenestra.py verify`).

Executes portable, zero-firmware repository verification gates (and optional
stock-firmware / 24-mutant Tier-2 gates) using isolated temporary directories
outside the repository working tree:

  Tier 0 (Fast Mechanical Invariants):
    1. Source distribution inventory (`verify_source.py --distribution`).
    2. Architecture & complexity ratchet (`host/verify_architecture_boundaries.py --ratchet-check`).
    3. Anti-Maginot test quality gate (`host/verify_test_quality.py`).
    4. Frozen Card Loader immutability & synthetic 8 KiB AArch64 build
      (`host/verify_frozen_loader.py`).
    5. Declarative target profile static contract check
       (`host/verify_target_rom_contracts.py --static-only`, when present).

  Tier 1 (Parallel Behavioral, Sanitizer, Emulator, and VFS Suite):
    6. Parallel unit, C11/C++17 SDK, GCC ASan/UBSan/TSan, Unicorn AArch64, and
       QEMU EL1 SMP suite (`host/run_tests_parallel.py`).
    7. Isolated Linux VFS mount-namespace integration (`tests/test_linux_file_overlay.py`
       under `unshare` when available natively or via Linux runner).

  Tier 2 (Optional Deep Mutation & Stock-Firmware Full-Binary Gates):
    8. Stock-ROM disassembly contracts, full-binary Unicorn lifecycle E2E, and
       AnyZCam `.zplugin` replay inspection when `--firmware` / `--firmware-dir`
       is supplied.
    9. 24-mutant 100% kill-rate gate (`host/verify_mutation_kill_rate.py`) when
       `--with-mutants` is supplied.
   10. 200+ unbiased C11 auto-mutation >=98% non-equivalent kill-rate gate
       (`host/run_auto_mutation_sweep.py`) when `--with-auto-mutants` is supplied.
   11. Instruction-quantum preemptive Unicorn ARM64 chaos & race gate
       (`host/run_binary_chaos_preempt.py`, stock-ROM when `--firmware` is supplied
       or `--synthetic` otherwise) when `--with-chaos` is supplied.

Under `--strict`, fail-closed toolchain flags (`FENESTRA_STRICT_TESTS=1`,
`FENESTRA_REQUIRE_SANITIZERS=1`, `FENESTRA_REQUIRE_QEMU=1`,
`FENESTRA_REQUIRE_CLANG=1`, `FENESTRA_REQUIRE_UNICORN=1`) are enforced and ANY
failed step OR unexempted skipped test exits non-zero (`exit 1`).
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


REPO_ROOT = Path(__file__).resolve().parents[1]

TEST_HEADER_LINE_RE = re.compile(r"^test_[A-Za-z0-9_]+\s+\([^)]+\)$")
SKIP_LINE_RE = re.compile(
    r"^(?P<head>.+?)\s+\.\.\.\s+skipped\s+'(?P<reason>.*)'$"
)
SUMMARY_TOTALS_RE = re.compile(
    r"^TOTAL_MODULES=(?P<mods>\d+)\s+TOTAL_RAN=(?P<ran>\d+)\s+"
    r"TOTAL_SKIPPED=(?P<skipped>\d+)\s+FAILED=(?P<failed>\d+)",
    re.MULTILINE,
)
FAILED_MODULE_LINE_RE = re.compile(
    r"^\s+(?P<mod>test_[A-Za-z0-9_]+\.py):\s+rc=(?!0\b)\d+",
    re.MULTILINE,
)
VFS_RAN_RE = re.compile(r"^Ran\s+(?P<ran>\d+)\s+tests?\b", re.MULTILINE)
FIRMWARE_SKIP_REASON_RE = re.compile(
    r"(?:FENESTRA_TEST_[A-Z0-9_]*FW|firmware image not available|pinned firmware images)",
    re.IGNORECASE,
)


@dataclass
class StepReceipt:
    name: str
    tier: int
    returncode: int
    passed: bool
    duration_sec: float
    summary: str


def _is_exempt_skip(reason: str, *, has_all_firmware: bool) -> bool:
    if os.name == "nt" and "linux syscall helper" in reason.lower():
        return True
    if os.name != "nt" and ("windows com" in reason.lower() or "wpd requires windows" in reason.lower()):
        return True
    if not has_all_firmware and FIRMWARE_SKIP_REASON_RE.search(reason):
        return True
    return False


def _resolve_tmp_base(repo: Path, explicit_tmp: Path | None) -> Path:
    if explicit_tmp is not None:
        base = explicit_tmp.resolve()
    else:
        if str(repo / "tests") not in sys.path:
            sys.path.insert(0, str(repo / "tests"))
        try:
            import _native_runner as nr  # type: ignore
            base = nr.default_tmp_root().resolve()
        except Exception:
            base = Path(os.environ.get("FENESTRA_TMP_DIR") or tempfile.gettempdir()).resolve()
    if base == repo or repo in base.parents:
        raise ValueError(f"--tmp-dir ({base}) must be outside repository root ({repo})")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _build_child_env(repo: Path, tmp_dir: Path, *, strict: bool, fw_map: dict[str, Path]) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["FENESTRA_TMP_DIR"] = str(tmp_dir)
    env["FENESTRA_TMPDIR"] = str(tmp_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    if strict:
        env["FENESTRA_STRICT_TESTS"] = "1"
        env["FENESTRA_REQUIRE_SANITIZERS"] = "1"
        env["FENESTRA_REQUIRE_QEMU"] = "1"
        env["FENESTRA_REQUIRE_CLANG"] = "1"
        env["FENESTRA_REQUIRE_UNICORN"] = "1"
    for tname, fpath in fw_map.items():
        fam = tname.split("-", 1)[0].upper()
        env.setdefault(f"FENESTRA_TEST_{fam}_FW", str(fpath))
    py_parts = [str(repo / "tests"), str(repo / "host"), str(repo)]
    if env.get("PYTHONPATH"):
        py_parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(py_parts)
    return env


def _run_step(
    name: str,
    tier: int,
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int = 900,
) -> tuple[StepReceipt, str, str]:
    t0 = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    dt = round(time.monotonic() - t0, 3)
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    tail = lines[-1][:240] if lines else f"rc={proc.returncode}"
    rec = StepReceipt(
        name=name,
        tier=tier,
        returncode=proc.returncode,
        passed=(proc.returncode == 0),
        duration_sec=dt,
        summary=tail,
    )
    return rec, proc.stdout or "", proc.stderr or ""


def _try_run_linux_vfs_step(repo: Path, env: dict[str, str], *, strict: bool) -> tuple[StepReceipt, str, str] | None:
    """Run Linux VFS overlay test in an isolated mount namespace when supported."""
    t0 = time.monotonic()
    if os.name != "nt":
        if not shutil.which("unshare"):
            if strict:
                return (
                    StepReceipt("linux_vfs_overlay", 1, 1, False, 0.0, "unshare unavailable on Linux under --strict"),
                    "",
                    "unshare unavailable on Linux under --strict\n",
                )
            return None
        vfs_env = env.copy()
        vfs_env["FENESTRA_TEST_MOUNTS"] = "1"
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            cmd = ["unshare", "--mount", "--propagation", "private", sys.executable, "-B",
                   "-m", "unittest", "discover", "-s", "tests", "-p", "test_linux_*overlay*.py", "-v"]
        elif shutil.which("sudo"):
            cmd = ["sudo", "-n", "env", "FENESTRA_TEST_MOUNTS=1", "PYTHONDONTWRITEBYTECODE=1",
                   "unshare", "--mount", "--propagation", "private", sys.executable, "-B",
                   "-m", "unittest", "discover", "-s", "tests", "-p", "test_linux_*overlay*.py", "-v"]
        else:
            if strict:
                return (
                    StepReceipt("linux_vfs_overlay", 1, 1, False, 0.0, "root/sudo unavailable for Linux VFS under --strict"),
                    "",
                    "root/sudo unavailable for Linux VFS under --strict\n",
                )
            return None
        proc = subprocess.run(cmd, cwd=str(repo), env=vfs_env, capture_output=True, text=True, timeout=120)
        dt = round(time.monotonic() - t0, 3)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        m_ran = VFS_RAN_RE.search(combined)
        ok = proc.returncode == 0 and m_ran is not None and int(m_ran.group("ran")) >= 2 and "OK" in combined and "skipped=" not in combined
        tail = [ln.strip() for ln in combined.splitlines() if ln.strip()]
        return (
            StepReceipt("linux_vfs_overlay", 1, 0 if ok else (proc.returncode or 1), ok, dt,
                        tail[-1][:240] if tail else f"rc={proc.returncode}"),
            proc.stdout or "",
            proc.stderr or "",
        )

    # Windows host with WSL Linux runner: sync staged repo (if non-automounted) and run isolated mount namespace check.
    if str(repo / "tests") not in sys.path:
        sys.path.insert(0, str(repo / "tests"))
    try:
        import _native_runner as nr  # type: ignore
        distro = nr.wsl_distro()
    except Exception:
        distro = None
    if not distro:
        return None
    repo_wsl = nr.to_runner_path(repo)
    nr.run_cmd(["test", "-d", repo_wsl], capture_output=True, timeout=30)
    cmd = [
        "wsl", "-d", distro, "-u", "root", "--",
        "env", "PYTHONDONTWRITEBYTECODE=1", "FENESTRA_TEST_MOUNTS=1",
        "unshare", "--mount", "--propagation", "private",
        "python3", "-B", "-m", "unittest", "discover",
        "-s", f"{repo_wsl}/tests", "-p", "test_linux_*overlay*.py", "-v",
    ]
    wsl_env = nr._wsl_subprocess_env(env) if hasattr(nr, "_wsl_subprocess_env") else env
    proc = subprocess.run(cmd, cwd=str(repo), env=wsl_env, capture_output=True, text=True, timeout=120)
    dt = round(time.monotonic() - t0, 3)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m_ran = VFS_RAN_RE.search(combined)
    ok = proc.returncode == 0 and m_ran is not None and int(m_ran.group("ran")) >= 2 and "OK" in combined and "skipped=" not in combined
    tail = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    return (
        StepReceipt("linux_vfs_overlay", 1, 0 if ok else (proc.returncode or 1), ok, dt,
                    tail[-1][:240] if tail else f"rc={proc.returncode}"),
        proc.stdout or "",
        proc.stderr or "",
    )


def _parse_firmware_args(repo: Path, fw_pairs: list[str], fw_dir: Path | None) -> dict[str, Path]:
    if str(repo / "host") not in sys.path:
        sys.path.insert(0, str(repo / "host"))
    from platform_profiles import PROFILES, read_stock_application  # type: ignore
    import hashlib

    resolved: dict[str, Path] = {}
    for item in fw_pairs:
        if "=" not in item:
            raise ValueError(f"expected TARGET=PATH for --firmware, got {item!r}")
        target, raw = item.split("=", 1)
        target = target.strip()
        if target not in PROFILES:
            raise ValueError(f"unknown target {target!r} (expected one of {', '.join(PROFILES)})")
        resolved[target] = Path(raw).resolve(strict=True)

    if fw_dir is not None:
        scan_dir = fw_dir.resolve(strict=True)
        want_by_sha = {cfg["sha256"].lower(): name for name, cfg in PROFILES.items() if name not in resolved}
        for cand in sorted(scan_dir.rglob("*")):
            if not cand.is_file() or not want_by_sha:
                continue
            for sha_hex, tname in list(want_by_sha.items()):
                try:
                    app = read_stock_application(PROFILES[tname], cand)
                except Exception:
                    continue
                if hashlib.sha256(app).hexdigest().lower() == sha_hex:
                    resolved[tname] = cand
                    del want_by_sha[sha_hex]
                    break
    return resolved


def run_verify(
    *,
    repo: Path = REPO_ROOT,
    strict: bool = False,
    with_mutants: bool = False,
    with_auto_mutants: bool = False,
    with_chaos: bool = False,
    chaos_seeds: str = "20",
    jobs: int | None = None,
    firmware: list[str] | None = None,
    firmware_dir: Path | None = None,
    tmp_dir: Path | None = None,
    json_out: Path | None = None,
    pattern: str = "test_*.py",
    skip_tier0: bool = False,
    timeout: int = 900,
) -> tuple[int, dict]:
    t_all = time.monotonic()
    repo = repo.resolve()
    workers = jobs if (jobs is not None and jobs >= 1) else min(16, max(1, os.cpu_count() or 4))
    tmp_base = _resolve_tmp_base(repo, tmp_dir)
    fw_map = _parse_firmware_args(repo, firmware or [], firmware_dir)

    if str(repo / "host") not in sys.path:
        sys.path.insert(0, str(repo / "host"))
    from platform_profiles import PROFILES  # type: ignore
    has_all_fw = len(fw_map) == len(PROFILES)

    steps: list[StepReceipt] = []
    step_logs: list[tuple[StepReceipt, str, str]] = []
    exempt_skips: list[dict[str, str]] = []
    unexempted_skips: list[dict[str, str]] = []
    failed_module_names: list[str] = []
    total_modules = 0
    total_ran = 0
    total_skipped = 0
    failed_modules = 0
    mutant_report: dict | None = None
    auto_mutant_report: dict | None = None
    chaos_report: dict | None = None
    failure_log_dir: Path | None = None

    def _record_step(rec: StepReceipt, out: str, err: str) -> None:
        steps.append(rec)
        step_logs.append((rec, out, err))

    with tempfile.TemporaryDirectory(dir=tmp_base, prefix="fx-verify-all-") as run_td_str:
        run_td = Path(run_td_str)
        env = _build_child_env(repo, run_td, strict=strict, fw_map=fw_map)

        # ---------------- TIER 0 ----------------
        if not skip_tier0:
            r_src, o_src, e_src = _run_step(
                "verify_source_distribution",
                0,
                [sys.executable, "-B", str(repo / "verify_source.py"), "--distribution"],
                cwd=repo,
                env=env,
                timeout=120,
            )
            _record_step(r_src, o_src, e_src)

            r_arch, o_arch, e_arch = _run_step(
                "verify_architecture_boundaries",
                0,
                [
                    sys.executable, "-B", str(repo / "host" / "verify_architecture_boundaries.py"),
                    "--baseline", str(repo / "host" / "architecture_baseline.json"),
                    "--ratchet-check",
                ],
                cwd=repo,
                env=env,
                timeout=120,
            )
            _record_step(r_arch, o_arch, e_arch)

            r_vtq, o_vtq, e_vtq = _run_step(
                "verify_test_quality",
                0,
                [sys.executable, "-B", str(repo / "host" / "verify_test_quality.py"), "--root", str(repo)],
                cwd=repo,
                env=env,
                timeout=120,
            )
            _record_step(r_vtq, o_vtq, e_vtq)

            fl_work = run_td / "loader_verify"
            r_fl, o_fl, e_fl = _run_step(
                "verify_frozen_loader",
                0,
                [
                    sys.executable, "-B", str(repo / "host" / "verify_frozen_loader.py"),
                    "--repo", str(repo),
                    "--baseline", str(repo / "host" / "architecture_baseline.json"),
                    "--work-dir", str(fl_work),
                ],
                cwd=repo,
                env=env,
                timeout=180,
            )
            shutil.rmtree(fl_work, ignore_errors=True)
            _record_step(r_fl, o_fl, e_fl)

            rom_script = repo / "host" / "verify_target_rom_contracts.py"
            if rom_script.is_file() and not fw_map:
                r_rom_static, o_rs, e_rs = _run_step(
                    "verify_target_rom_contracts_static",
                    0,
                    [sys.executable, "-B", str(rom_script), "--static-only"],
                    cwd=repo,
                    env=env,
                    timeout=120,
                )
                _record_step(r_rom_static, o_rs, e_rs)

        # ---------------- TIER 1 ----------------
        par_tmp = run_td / "parallel_tests"
        par_tmp.mkdir(parents=True, exist_ok=True)
        par_log = run_td / "parallel_summary.log"
        par_raw = run_td / "parallel_raw.log"
        r_par, par_out, par_err = _run_step(
            "run_tests_parallel",
            1,
            [
                sys.executable, "-B", str(repo / "host" / "run_tests_parallel.py"),
                "--repo", str(repo),
                "--workers", str(workers),
                "--tmp-dir", str(par_tmp),
                "--pattern", pattern,
                "--timeout", str(timeout),
                "--log", str(par_log),
                "--raw-log", str(par_raw),
                "--overwrite",
            ],
            cwd=repo,
            env=env,
            timeout=max(timeout * 4, 1800),
        )
        shutil.rmtree(par_tmp, ignore_errors=True)

        summary_txt = par_log.read_text(encoding="utf-8", errors="replace") if par_log.is_file() else (par_out + "\n" + par_err)
        raw_txt = par_raw.read_text(encoding="utf-8", errors="replace") if par_raw.is_file() else summary_txt
        m_tot = SUMMARY_TOTALS_RE.search(summary_txt)
        if m_tot:
            total_modules = int(m_tot.group("mods"))
            total_ran = int(m_tot.group("ran"))
            total_skipped = int(m_tot.group("skipped"))
            failed_modules = int(m_tot.group("failed"))
            r_par.summary = (
                f"modules={total_modules} ran={total_ran} skipped={total_skipped} failed={failed_modules}"
            )
        for m_fm in FAILED_MODULE_LINE_RE.finditer(summary_txt):
            mod_name = m_fm.group("mod")
            if mod_name not in failed_module_names:
                failed_module_names.append(mod_name)

        prev_nonempty = ""
        for ln in raw_txt.splitlines():
            stripped = ln.strip()
            if not stripped:
                continue
            ms = SKIP_LINE_RE.match(stripped)
            if ms:
                head = ms.group("head").strip()
                if not head.startswith("test_") and TEST_HEADER_LINE_RE.match(prev_nonempty):
                    test_id = prev_nonempty
                else:
                    test_id = head
                entry = {"test": test_id, "reason": ms.group("reason")}
                if _is_exempt_skip(entry["reason"], has_all_firmware=has_all_fw):
                    exempt_skips.append(entry)
                else:
                    unexempted_skips.append(entry)
            prev_nonempty = stripped

        unaccounted_skips = max(0, total_skipped - (len(exempt_skips) + len(unexempted_skips)))
        if strict and (unexempted_skips or unaccounted_skips > 0 or total_ran == 0):
            r_par.passed = False
            if r_par.returncode == 0:
                r_par.returncode = 1
            r_par.summary += (
                f" [STRICT FAIL: unexempted_skips={len(unexempted_skips)} unaccounted_skips={unaccounted_skips}]"
            )
        _record_step(r_par, par_out, par_err)

        if pattern == "test_*.py":
            vfs_res = _try_run_linux_vfs_step(repo, env, strict=strict)
            if vfs_res is not None:
                _record_step(*vfs_res)

        # ---------------- TIER 2 (Stock ROM / E2E / Dist / Mutants) ----------------
        if fw_map:
            fw_cli: list[str] = []
            for tname, fpath in sorted(fw_map.items()):
                fw_cli.extend(["--firmware", f"{tname}={fpath}"])

            rom_script = repo / "host" / "verify_target_rom_contracts.py"
            if rom_script.is_file():
                rom_cmd = [sys.executable, "-B", str(rom_script), *fw_cli]
                if has_all_fw:
                    rom_cmd.append("--require-all-targets")
                r_rom, o_rom, e_rom = _run_step("verify_target_rom_contracts_rom", 2, rom_cmd, cwd=repo, env=env, timeout=300)
                _record_step(r_rom, o_rom, e_rom)

            e2e_script = repo / "host" / "run_binary_e2e.py"
            if e2e_script.is_file():
                e2e_cmd = [sys.executable, "-B", str(e2e_script), *fw_cli]
                if has_all_fw:
                    e2e_cmd.append("--require-all-targets")
                r_e2e, o_e2e, e_e2e = _run_step("run_binary_e2e_rom", 2, e2e_cmd, cwd=repo, env=env, timeout=900)
                _record_step(r_e2e, o_e2e, e_e2e)

            dist_out = run_td / "dist_verify"
            r_dist, o_dist, e_dist = _run_step(
                "verify_dist",
                2,
                [
                    sys.executable, "-B", str(repo / "host" / "verify_dist.py"),
                    "--repo", str(repo),
                    "--output", str(dist_out),
                    "--overwrite",
                    *fw_cli,
                ],
                cwd=repo,
                env=env,
                timeout=900,
            )
            shutil.rmtree(dist_out, ignore_errors=True)
            _record_step(r_dist, o_dist, e_dist)

        if with_mutants:
            mut_work = run_td / "mutants_work"
            mut_json = run_td / "mutants_report.json"
            mut_jobs = max(1, min(6, workers))
            r_mut, o_mut, e_mut = _run_step(
                "verify_mutation_kill_rate",
                2,
                [
                    sys.executable, "-B", str(repo / "host" / "verify_mutation_kill_rate.py"),
                    "--repo", str(repo),
                    "--work-dir", str(mut_work),
                    "--jobs", str(mut_jobs),
                    "--json-out", str(mut_json),
                ],
                cwd=repo,
                env=env,
                timeout=1800,
            )
            if mut_json.is_file():
                mutant_report = json.loads(mut_json.read_text(encoding="utf-8"))
                r_mut.summary = (
                    f"killed={mutant_report.get('killed')}/{mutant_report.get('total_mutants')} "
                    f"({mutant_report.get('kill_rate_percent')}%) "
                    f"compile_errors={mutant_report.get('compile_errors')}"
                )
            shutil.rmtree(mut_work, ignore_errors=True)
            _record_step(r_mut, o_mut, e_mut)

        if with_auto_mutants:
            auto_mut_script = repo / "host" / "run_auto_mutation_sweep.py"
            auto_mut_json = run_td / "auto_mutants_report.json"
            auto_jobs = max(1, min(24, workers))
            r_am, o_am, e_am = _run_step(
                "run_auto_mutation_sweep",
                2,
                [
                    sys.executable, "-B", str(auto_mut_script),
                    "--repo", str(repo),
                    "--jobs", str(auto_jobs),
                    "--json-out", str(auto_mut_json),
                ],
                cwd=repo,
                env=env,
                timeout=3600,
            )
            if auto_mut_json.is_file():
                auto_mutant_report = json.loads(auto_mut_json.read_text(encoding="utf-8"))
                r_am.summary = (
                    f"valid={auto_mutant_report.get('total_compile_valid')} "
                    f"killed={auto_mutant_report.get('killed')}/{auto_mutant_report.get('non_equivalent_total')} "
                    f"({auto_mutant_report.get('non_equivalent_kill_rate_pct')}%) "
                    f"survived={auto_mutant_report.get('survived_non_equivalent')}"
                )
            _record_step(r_am, o_am, e_am)

        if with_chaos:
            chaos_script = repo / "host" / "run_binary_chaos_preempt.py"
            chaos_json = run_td / "preemptive_chaos_report.json"
            chaos_cmd = [
                sys.executable, "-B", str(chaos_script),
                "--seeds", str(chaos_seeds),
                "--jobs", str(workers),
                "--json-out", str(chaos_json),
            ]
            if fw_map:
                for tname, fpath in sorted(fw_map.items()):
                    chaos_cmd.extend(["--firmware", f"{tname}={fpath}"])
                if has_all_fw:
                    chaos_cmd.append("--require-all-targets")
            else:
                chaos_cmd.append("--synthetic")
            r_ch, o_ch, e_ch = _run_step(
                "run_binary_chaos_preempt",
                2,
                chaos_cmd,
                cwd=repo,
                env=env,
                timeout=1800,
            )
            if chaos_json.is_file():
                chaos_report = json.loads(chaos_json.read_text(encoding="utf-8"))
                csum = chaos_report.get("summary") or {}
                r_ch.summary = (
                    f"mode={chaos_report.get('mode')} "
                    f"passed={csum.get('total_passed')}/{csum.get('total_target_seed_runs')} "
                    f"switches={csum.get('total_context_switches')} clrex={csum.get('total_clrex_executed')}"
                )
            _record_step(r_ch, o_ch, e_ch)

        overall_ok = all(s.passed for s in steps)
        if not overall_ok:
            if json_out is not None:
                failure_log_dir = json_out.resolve().parent / f"{json_out.stem}_failure_logs"
            else:
                failure_log_dir = tmp_base / f"fenestra-verify-failed-{int(time.time())}-{os.getpid()}"
            failure_log_dir.mkdir(parents=True, exist_ok=True)
            if par_log.is_file():
                shutil.copy2(par_log, failure_log_dir / "parallel_summary.log")
            else:
                (failure_log_dir / "parallel_summary.log").write_text(summary_txt, encoding="utf-8", newline="\n")
            if par_raw.is_file():
                shutil.copy2(par_raw, failure_log_dir / "parallel_raw.log")
            else:
                (failure_log_dir / "parallel_raw.log").write_text(raw_txt, encoding="utf-8", newline="\n")
            for extra_json_name in ("mutants_report.json", "auto_mutants_report.json", "preemptive_chaos_report.json"):
                extra_src = run_td / extra_json_name
                if extra_src.is_file():
                    shutil.copy2(extra_src, failure_log_dir / extra_json_name)
            for rec, s_out, s_err in step_logs:
                if not rec.passed:
                    (failure_log_dir / f"{rec.name}.stdout.log").write_text(s_out, encoding="utf-8", newline="\n")
                    (failure_log_dir / f"{rec.name}.stderr.log").write_text(s_err, encoding="utf-8", newline="\n")

    wall_sec = round(time.monotonic() - t_all, 3)
    report = {
        "schema": "fenestra.verify-all/v1",
        "passed": overall_ok,
        "strict": strict,
        "with_mutants": with_mutants,
        "with_auto_mutants": with_auto_mutants,
        "with_chaos": with_chaos,
        "firmware_targets_verified": sorted(fw_map.keys()),
        "wall_seconds": wall_sec,
        "failure_log_dir": str(failure_log_dir) if failure_log_dir is not None else None,
        "tests": {
            "modules": total_modules,
            "ran": total_ran,
            "skipped_total": total_skipped,
            "skipped_exempt": exempt_skips,
            "skipped_unexempted": unexempted_skips,
            "failed_modules": failed_modules,
            "failed_module_names": failed_module_names,
        },
        "steps": [asdict(s) for s in steps],
    }
    if mutant_report is not None:
        report["mutation_gate"] = {
            "total_mutants": mutant_report.get("total_mutants"),
            "killed": mutant_report.get("killed"),
            "survived": mutant_report.get("survived"),
            "compile_errors": mutant_report.get("compile_errors"),
            "kill_rate_percent": mutant_report.get("kill_rate_percent"),
            "passed": mutant_report.get("passed"),
        }
    if auto_mutant_report is not None:
        report["auto_mutation_gate"] = {
            "total_compile_valid": auto_mutant_report.get("total_compile_valid"),
            "non_equivalent_total": auto_mutant_report.get("non_equivalent_total"),
            "killed": auto_mutant_report.get("killed"),
            "survived_non_equivalent": auto_mutant_report.get("survived_non_equivalent"),
            "equivalent_documented": auto_mutant_report.get("equivalent_documented"),
            "non_equivalent_kill_rate_pct": auto_mutant_report.get("non_equivalent_kill_rate_pct"),
            "passed": auto_mutant_report.get("passed"),
        }
    if chaos_report is not None:
        report["preemptive_chaos_gate"] = {
            "mode": chaos_report.get("mode"),
            "summary": chaos_report.get("summary"),
        }

    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")

    for s in steps:
        tag = "PASS" if s.passed else "FAIL"
        print(f"[Tier {s.tier} {tag}] {s.name} ({s.duration_sec:.2f}s): {s.summary}")
    if unexempted_skips:
        for sk in unexempted_skips:
            print(f"  [UNEXEMPTED SKIP] {sk['test']}: {sk['reason']}", file=sys.stderr)
    if failure_log_dir is not None:
        print(f"  [FAILURE LOGS PRESERVED] {failure_log_dir}", file=sys.stderr)

    verdict = "VERIFY PASS" if overall_ok else "VERIFY FAIL"
    print(
        f"{verdict}: steps={sum(1 for s in steps if s.passed)}/{len(steps)} "
        f"tests_ran={total_ran} exempt_skips={len(exempt_skips)} "
        f"unexempted_skips={len(unexempted_skips)} strict={strict} wall={wall_sec:.2f}s"
    )
    return (0 if overall_ok else 1), report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=REPO_ROOT, help="Repository root (default: parent of host/)")
    ap.add_argument("--strict", action="store_true", help="Fail closed on any missing toolchain or unexempted test skip")
    ap.add_argument("--with-mutants", action="store_true", help="Also run the 24-mutant 100%% kill-rate Tier-2 gate")
    ap.add_argument("--with-auto-mutants", action="store_true", help="Also run the 200+ unbiased C11 auto-mutation >=98%% kill-rate Tier-2 gate")
    ap.add_argument("--with-chaos", action="store_true", help="Also run the instruction-quantum preemptive Unicorn ARM64 chaos Tier-2 gate")
    ap.add_argument("--chaos-seeds", default="20", help="Seeds per target for --with-chaos (default: 20)")
    ap.add_argument("--jobs", type=int, default=None, help="Parallel worker count")
    ap.add_argument("--firmware", action="append", default=[], metavar="TARGET=PATH",
                    help="Optional stock firmware path for Tier-2 ROM/E2E/dist verification (repeatable)")
    ap.add_argument("--firmware-dir", type=Path, default=None,
                    help="Optional directory to auto-discover stock firmware payloads by SHA-256")
    ap.add_argument("--tmp-dir", type=Path, default=None, help="Base temporary directory outside --repo")
    ap.add_argument("--json-out", type=Path, default=None, help="Write machine-readable JSON verification receipt")
    ap.add_argument("--pattern", default="test_*.py", help="Test filename glob pattern (default: test_*.py)")
    ap.add_argument("--skip-tier0", action="store_true", help="Skip Tier-0 static checks (for targeted Tier-1 runs)")
    ap.add_argument("--timeout", type=int, default=900, help="Per-test-module timeout in seconds (default: 900)")
    args = ap.parse_args(argv)
    rc, _ = run_verify(
        repo=args.repo,
        strict=args.strict,
        with_mutants=args.with_mutants,
        with_auto_mutants=args.with_auto_mutants,
        with_chaos=args.with_chaos,
        chaos_seeds=args.chaos_seeds,
        jobs=args.jobs,
        firmware=args.firmware,
        firmware_dir=args.firmware_dir,
        tmp_dir=args.tmp_dir,
        json_out=args.json_out,
        pattern=args.pattern,
        skip_tier0=args.skip_tier0,
        timeout=args.timeout,
    )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
