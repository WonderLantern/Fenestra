"""Positive-control and live-repo verification tests for host/verify_test_quality.py."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "host", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import default_tmp_root  # noqa: E402
import verify_test_quality as vtq  # noqa: E402


class VerifyTestQualityTests(unittest.TestCase):
    def test_live_repo_passes_zero_violations(self) -> None:
        report = vtq.verify_repo_tests(ROOT)
        self.assertTrue(report["ok"], "\n".join(report["violations"][:20]))
        self.assertGreaterEqual(report["files_scanned"], 65)
        self.assertGreaterEqual(report["total_tests"], 300)

    def test_positive_controls_catch_r_test_01_through_04(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        cases = [
            (
                "test_r01_proxy.py",
                "import unittest\nfrom pathlib import Path\nROOT = Path('.')\n"
                "class T(unittest.TestCase):\n"
                "    def test_bad(self):\n"
                "        s = (ROOT / 'src/platform.c').read_text()\n"
                "        self.assertIn('fx_platform_init', s)\n",
                "[R-TEST-01]",
            ),
            (
                "test_r01_slice.py",
                "import unittest\nfrom pathlib import Path\nROOT = Path('.')\n"
                "class T(unittest.TestCase):\n"
                "    def test_bad(self):\n"
                "        fn = _extract_c_function(ROOT / 'src/platform.c', 'fx_platform_init(')\n"
                "        self.assertTrue(fn)\n",
                "[R-TEST-01]",
            ),
            (
                "test_r02_skip.py",
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_bad(self):\n"
                "        self.skipTest('clang unavailable')\n"
                "        self.assertTrue(True)\n",
                "[R-TEST-02]",
            ),
            (
                "test_r03_empty.py",
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_empty(self):\n"
                "        x = 1\n",
                "[R-TEST-03]",
            ),
            (
                "test_r03_self_cmp.py",
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_vacuous(self):\n"
                "        x = 42\n"
                "        self.assertEqual(x, x)\n",
                "[R-TEST-03]",
            ),
            (
                "test_r04_build.py",
                "import unittest\nfrom pathlib import Path\nROOT = Path('.')\n"
                "class T(unittest.TestCase):\n"
                "    def test_pollute(self):\n"
                "        d = ROOT / " + "'build'\n"
                "        self.assertIsNotNone(d)\n",
                "[R-TEST-04]",
            ),
        ]
        with tempfile.TemporaryDirectory(prefix="fx-vtq-pos-", dir=tmp_root) as td:
            for fname, src, expected_rule in cases:
                p = Path(td) / fname
                p.write_text(src, encoding="utf-8", newline="\n")
                violations, _ = vtq.verify_test_file(p)
                self.assertTrue(
                    any(expected_rule in v for v in violations),
                    f"{fname} expected {expected_rule}, got: {violations}",
                )


if __name__ == "__main__":
    unittest.main()
