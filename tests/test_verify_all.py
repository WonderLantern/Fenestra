"""Behavioral and positive-control tests for host/verify_all.py, `fenestra.py verify`, and `verify_source.py --distribution`."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "host", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import default_tmp_root  # noqa: E402
import verify_all  # noqa: E402


class VerifyAllTests(unittest.TestCase):
    def _make_mini_repo(self, base: Path, test_code: str) -> Path:
        repo = base / "mini_repo"
        (repo / "host").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        shutil.copy2(ROOT / "host" / "run_tests_parallel.py", repo / "host" / "run_tests_parallel.py")
        shutil.copy2(ROOT / "host" / "verify_all.py", repo / "host" / "verify_all.py")
        shutil.copy2(ROOT / "host" / "platform_profiles.py", repo / "host" / "platform_profiles.py")
        shutil.copy2(ROOT / "host" / "profile_registry.py", repo / "host" / "profile_registry.py")
        shutil.copytree(ROOT / "targets", repo / "targets")
        shutil.copy2(ROOT / "tests" / "_native_runner.py", repo / "tests" / "_native_runner.py")
        (repo / "tests" / "test_sample.py").write_text(test_code, encoding="utf-8", newline="\n")
        return repo

    def test_strict_fails_closed_on_unexempted_skip_positive_control(self) -> None:
        """Positive control: verify_all --strict MUST exit non-zero when a child test skips."""
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        skipping_suite = (
            "import unittest\n"
            "class SampleSkipTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertEqual(2 + 2, 4)\n"
            "    def test_sneaky_skip(self):\n"
            "        \"\"\"Docstring skip must also be parsed accurately.\"\"\"\n"
            "        self.skipTest('synthetic missing optional tool')\n"
        )
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-va-pos-") as td:
            d = Path(td)
            mini = self._make_mini_repo(d, skipping_suite)
            work_tmp = d / "tmp"
            json_strict = d / "strict.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc_strict, rep_strict = verify_all.run_verify(
                    repo=mini,
                    strict=True,
                    jobs=2,
                    tmp_dir=work_tmp,
                    json_out=json_strict,
                    pattern="test_sample.py",
                    skip_tier0=True,
                )
            self.assertEqual(rc_strict, 1, f"expected strict failure on skip, got: {rep_strict}")
            self.assertFalse(rep_strict["passed"])
            self.assertEqual(len(rep_strict["tests"]["skipped_unexempted"]), 1)
            self.assertIn("test_sneaky_skip", rep_strict["tests"]["skipped_unexempted"][0]["test"])
            self.assertIn("synthetic missing optional tool", rep_strict["tests"]["skipped_unexempted"][0]["reason"])
            self.assertIsNotNone(rep_strict["failure_log_dir"])
            self.assertTrue((Path(rep_strict["failure_log_dir"]) / "parallel_raw.log").is_file())
            self.assertFalse((mini / "build").exists(), "verify_all must never create repo/build")

            # Non-strict mode records the skip without failing when rc==0.
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc_non_strict, rep_non_strict = verify_all.run_verify(
                    repo=mini,
                    strict=False,
                    jobs=2,
                    tmp_dir=work_tmp,
                    pattern="test_sample.py",
                    skip_tier0=True,
                )
            self.assertEqual(rc_non_strict, 0)
            self.assertTrue(rep_non_strict["passed"])
            self.assertIsNone(rep_non_strict["failure_log_dir"])

    def test_failed_test_preserves_raw_logs_and_failed_module_names_positive_control(self) -> None:
        """Positive control: failing module must preserve parallel_raw.log/summary.log after TemporaryDirectory exits."""
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        failing_suite = (
            "import unittest\n"
            "class SampleFailTests(unittest.TestCase):\n"
            "    def test_explode(self):\n"
            "        self.fail('synthetic raw diagnostic boom')\n"
        )
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-va-fail-") as td:
            d = Path(td)
            mini = self._make_mini_repo(d, failing_suite)
            json_fail = d / "fail_receipt.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc_fail, rep_fail = verify_all.run_verify(
                    repo=mini,
                    strict=True,
                    jobs=1,
                    tmp_dir=d / "tmp",
                    json_out=json_fail,
                    pattern="test_sample.py",
                    skip_tier0=True,
                )
            self.assertEqual(rc_fail, 1)
            self.assertFalse(rep_fail["passed"])
            self.assertEqual(rep_fail["tests"]["failed_modules"], 1)
            self.assertEqual(rep_fail["tests"]["failed_module_names"], ["test_sample.py"])
            log_dir = Path(rep_fail["failure_log_dir"])
            self.assertTrue(log_dir.is_dir(), f"expected preserved failure log dir: {log_dir}")
            raw_log = (log_dir / "parallel_raw.log").read_text(encoding="utf-8")
            sum_log = (log_dir / "parallel_summary.log").read_text(encoding="utf-8")
            self.assertIn("synthetic raw diagnostic boom", raw_log)
            self.assertIn("test_sample.py: rc=1", sum_log)
            self.assertIn("[FAILURE LOGS PRESERVED]", buf.getvalue())

    def test_strict_allows_documented_firmware_skip_when_no_firmware_supplied(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        fw_skip_suite = (
            "import unittest\n"
            "class SampleFwSkipTests(unittest.TestCase):\n"
            "    def test_static_part(self):\n"
            "        self.assertTrue(True)\n"
            "    def test_rom_optional(self):\n"
            "        self.skipTest('FENESTRA_TEST_Z63_FW not set')\n"
        )
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-va-fw-") as td:
            d = Path(td)
            mini = self._make_mini_repo(d, fw_skip_suite)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc, rep = verify_all.run_verify(
                    repo=mini,
                    strict=True,
                    jobs=2,
                    tmp_dir=d / "tmp",
                    pattern="test_sample.py",
                    skip_tier0=True,
                )
            self.assertEqual(rc, 0, f"expected exempt firmware skip to pass: {rep}")
            self.assertEqual(len(rep["tests"]["skipped_exempt"]), 1)
            self.assertEqual(len(rep["tests"]["skipped_unexempted"]), 0)

    def test_verify_source_distribution_ignores_dot_git_but_rejects_unlisted_files(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-vsrc-") as td:
            mini = Path(td) / "dist_repo"
            mini.mkdir(parents=True)
            vs_bytes = (ROOT / "verify_source.py").read_bytes()
            (mini / "verify_source.py").write_bytes(vs_bytes)
            readme_bytes = b"hello\n"
            (mini / "README.md").write_bytes(readme_bytes)
            inv = {
                "schema": "fenestra.source-inventory/v1",
                "files": [
                    {"path": "README.md", "bytes": len(readme_bytes), "sha256": hashlib.sha256(readme_bytes).hexdigest()},
                    {"path": "verify_source.py", "bytes": len(vs_bytes), "sha256": hashlib.sha256(vs_bytes).hexdigest()},
                ],
            }
            (mini / "SOURCE-INVENTORY.json").write_text(json.dumps(inv, indent=2) + "\n", encoding="utf-8", newline="\n")
            (mini / ".git" / "objects").mkdir(parents=True)
            (mini / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8", newline="\n")

            ok = subprocess.run([sys.executable, "-B", str(mini / "verify_source.py"), "--distribution"],
                                cwd=str(mini), capture_output=True, text=True, timeout=30)
            self.assertEqual(ok.returncode, 0, ok.stderr)

            (mini / "unlisted_pollution.tmp").write_text("dirty\n", encoding="utf-8", newline="\n")
            bad = subprocess.run([sys.executable, "-B", str(mini / "verify_source.py"), "--distribution"],
                                 cwd=str(mini), capture_output=True, text=True, timeout=30)
            self.assertNotEqual(bad.returncode, 0, "must reject unlisted non-.git file")

    def test_fenestra_cli_verify_subcommand_wires_through(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-va-cli-") as td:
            json_out = Path(td) / "cli_verify.json"
            proc = subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "fenestra.py"), "verify",
                    "--strict", "--skip-tier0", "--jobs", "1",
                    "--tmp-dir", str(Path(td) / "tmp"),
                    "--pattern", "test_verify_test_quality.py",
                    "--json-out", str(json_out),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
            data = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertTrue(data["passed"])
            self.assertGreaterEqual(data["tests"]["ran"], 2)

    def test_optional_tier2_auto_mutants_and_chaos_gates_wire_and_fail_closed(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        ok_suite = (
            "import unittest\n"
            "class SampleOkTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertEqual(3 * 3, 9)\n"
        )
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-va-t2-") as td:
            d = Path(td)
            mini = self._make_mini_repo(d, ok_suite)
            (mini / "host" / "run_auto_mutation_sweep.py").write_text(
                "import argparse, json, pathlib\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('--repo')\n"
                "ap.add_argument('--jobs')\n"
                "ap.add_argument('--json-out', type=pathlib.Path)\n"
                "a = ap.parse_args()\n"
                "a.json_out.write_text(json.dumps({'total_compile_valid': 240, 'non_equivalent_total': 236,\n"
                "  'killed': 236, 'survived_non_equivalent': 0, 'equivalent_documented': 4,\n"
                "  'non_equivalent_kill_rate_pct': 100.0, 'passed': True}), encoding='utf-8')\n",
                encoding="utf-8",
                newline="\n",
            )
            (mini / "host" / "run_binary_chaos_preempt.py").write_text(
                "import argparse, json, pathlib, sys\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('--seeds')\n"
                "ap.add_argument('--jobs')\n"
                "ap.add_argument('--synthetic', action='store_true')\n"
                "ap.add_argument('--json-out', type=pathlib.Path)\n"
                "a = ap.parse_args()\n"
                "assert a.synthetic and a.seeds == '3'\n"
                "a.json_out.write_text(json.dumps({'mode': 'synthetic-zero-firmware',\n"
                "  'summary': {'total_passed': 15, 'total_target_seed_runs': 15,\n"
                "              'total_context_switches': 999, 'total_clrex_executed': 888}}), encoding='utf-8')\n",
                encoding="utf-8",
                newline="\n",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc, rep = verify_all.run_verify(
                    repo=mini,
                    strict=True,
                    with_auto_mutants=True,
                    with_chaos=True,
                    chaos_seeds="3",
                    jobs=2,
                    tmp_dir=d / "tmp",
                    pattern="test_sample.py",
                    skip_tier0=True,
                )
            self.assertEqual(rc, 0, f"expected Tier-2 pass, got: {rep}")
            self.assertEqual(rep["auto_mutation_gate"]["killed"], 236)
            self.assertEqual(rep["preemptive_chaos_gate"]["summary"]["total_passed"], 15)

            # Positive control: non-zero exit from run_auto_mutation_sweep MUST fail verify_all!
            (mini / "host" / "run_auto_mutation_sweep.py").write_text(
                "import sys; sys.exit(1)\n", encoding="utf-8", newline="\n"
            )
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc_bad, rep_bad = verify_all.run_verify(
                    repo=mini,
                    strict=True,
                    with_auto_mutants=True,
                    jobs=1,
                    tmp_dir=d / "tmp2",
                    pattern="test_sample.py",
                    skip_tier0=True,
                )
            self.assertEqual(rc_bad, 1)
            self.assertFalse(rep_bad["passed"])


if __name__ == "__main__":
    unittest.main()
