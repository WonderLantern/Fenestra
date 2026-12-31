#!/usr/bin/env python3
"""Tier-0 anti-Maginot test quality verifier for Fenestra's test suite.

Enforces mechanical test-integrity rules across ``tests/test_*.py`` in <2 s:
  - R-TEST-01: No unapproved ``.read_text()``/``.read_bytes()`` substring or regex
    behavioral proxies (nor regex C-function slicing like ``_extract_c_function``)
    on production C/ASM/header files (``src/``, ``include/``, ``linux/``). Source
    reads are permitted ONLY when:
      (a) the test injects a source mutation (``.replace(...)`` / concat), writes
          a temp copy, and executes a compiler or verifier subprocess in the same test;
      (b) the read is an explicitly annotated Tier-0 static ABI/header/closure check
          ``# test-quality: allow-static-contract (<reason>)`` in an allowlisted test.
  - R-TEST-02: No unconditional ``@unittest.skip`` and no unguarded toolchain
    ``skipTest`` calls lacking a fail-closed ``FENESTRA_STRICT_TESTS`` /
    ``FENESTRA_REQUIRE_*`` check (platform-OS and optional stock-ROM skips exempted).
  - R-TEST-03: No empty ``def test_*`` methods and no vacuous constant/variable
    self-comparisons (``assertEqual(x, x)`` on pure expressions).
  - R-TEST-04: No working-tree repo pollution (e.g. ``ROOT / 'build'`` temp dirs),
    except inside negative ``with self.assertRaises(...)`` rejection checks.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re


PROD_PATH_HINT_RE = re.compile(
    r"(?:^|['\"/\\])(?:src|include|linux)(?:['\"/\\]|$)"
    r"|\.(?:c|h|S|inc)(?:['\"]|$)"
)
GENERATED_OR_NON_PROD_RE = re.compile(
    r"(?:SDK-INVENTORY\.json|SOURCE-INVENTORY\.json|manifest\.json|module\.json|"
    r"core\.json|build\.json|zr_gen_addrs\.h|card_boot_profile\.h|keep\.txt|"
    r"\.wlm['\"]|\.nor['\"]|LICENSE|EXCEPTIONS\.md|NOTICE|docs/|examples/|host/|ms_obj|obj_map)"
)
EXEC_CALL_NAMES = frozenset({
    "run",
    "check_output",
    "check_call",
    "_run_c",
    "_run_c_harness",
    "_build_and_run",
    "_compile_run",
    "_compile_and_run",
    "_compile_run_wsl",
    "_compile_and_run_clang",
    "_run_vfl",
    "_assert_rule_catches",
    "run_cmd",
    "run_wsl",
    "wsl_run",
    "_m2_build_run",
    "_build_and_run_qemu",
})
STRICT_ENV_TOKENS = (
    "FENESTRA_STRICT_TESTS",
    "FENESTRA_REQUIRE_CLANG",
    "FENESTRA_REQUIRE_QEMU",
    "FENESTRA_REQUIRE_SANITIZERS",
    "FENESTRA_REQUIRE_LLVM",
    "FENESTRA_REQUIRE_UNICORN",
    "strict_tests_enabled",
    "require_sanitizers",
    "require_qemu",
)
OS_OR_FIRMWARE_SKIP_RE = re.compile(
    r"(?:sys\.platform|os\.name|Windows COM|Linux syscall|FENESTRA_TEST_MOUNTS|"
    r"firmware|FENESTRA_TEST_Z63_FW|_fw_path|pinned firmware images)",
    re.I,
)
STATIC_ANNOTATION_RE = re.compile(
    r"#\s*test-quality:\s*allow-static-contract\s*\(([^()\n]{4,})\)"
)

STATIC_CONTRACT_ALLOWLIST = frozenset({
    "test_architecture_boundaries.py",
    "test_card_payload.py",
    "test_nvm_guard.py",
    "test_r8_ecosystem.py",
    "test_sdk_cpp17_and_abi.py",
    "test_wave1_soft_limits.py",
    "test_z63_port.py",
})


def _node_src(lines: list[str], node: ast.AST) -> str:
    start = getattr(node, "lineno", 1) - 1
    end = getattr(node, "end_lineno", start + 1)
    return "\n".join(lines[max(0, start):min(len(lines), end)])


def _has_call_side_effect(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Call) for n in ast.walk(node))


def _assert_raises_line_ranges(tree: ast.AST) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.With):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call):
                    fn = ctx.func
                    name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                    if name == "assertRaises":
                        ranges.append((node.lineno, getattr(node, "end_lineno", node.lineno)))
    return ranges


def _collect_func_info(fn: ast.FunctionDef, lines: list[str]) -> dict:
    has_replace_or_mut = False
    has_write = False
    has_exec = False
    has_assert = False
    called_names: set[str] = set()
    prod_reads: list[tuple[int, str]] = []
    slicing_calls: list[tuple[int, str]] = []
    skips: list[tuple[int, str]] = []
    self_cmps: list[tuple[int, str]] = []
    fn_src = _node_src(lines, fn)
    has_strict_guard = any(tok in fn_src for tok in STRICT_ENV_TOKENS)

    for dec in fn.decorator_list:
        dec_txt = _node_src(lines, dec)
        if "unittest.skip(" in dec_txt or dec_txt.strip().startswith("@skip("):
            skips.append((dec.lineno, f"unconditional skip decorator: {dec_txt.strip()}"))
        elif "skipUnless" in dec_txt or "skipIf" in dec_txt:
            if not OS_OR_FIRMWARE_SKIP_RE.search(dec_txt) and not any(t in dec_txt for t in STRICT_ENV_TOKENS):
                skips.append((dec.lineno, f"unguarded skip decorator lacking FENESTRA_STRICT_TESTS/REQUIRE_*: {dec_txt.strip()}"))

    # Map assigned path variables so `p = ROOT / 'src/foo.c'; p.read_text()` is detected accurately.
    prod_path_vars: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            val_txt = _node_src(lines, node.value)
            if PROD_PATH_HINT_RE.search(val_txt) and not GENERATED_OR_NON_PROD_RE.search(val_txt):
                prod_path_vars.add(node.targets[0].id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            rhs_txt = _node_src(lines, node.right)
            if ("b'" in rhs_txt or 'b"' in rhs_txt or "/* " in rhs_txt or "\\n" in rhs_txt):
                has_replace_or_mut = True

    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            has_assert = True
            if isinstance(node.test, ast.Compare) and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq):
                left, right = node.test.left, node.test.comparators[0]
                if not _has_call_side_effect(left) and ast.dump(left) == ast.dump(right):
                    self_cmps.append((node.lineno, _node_src(lines, node).strip()))
        elif isinstance(node, ast.Call):
            func_name = ""
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                func_name = node.func.attr
            if func_name:
                called_names.add(func_name)
            if func_name == "_extract_c_function":
                slicing_calls.append((node.lineno, _node_src(lines, node).strip()))
            if func_name.startswith("assert") or func_name == "fail":
                has_assert = True
            if func_name in ("assertEqual", "assertIs") and len(node.args) >= 2:
                a0, a1 = node.args[0], node.args[1]
                if not _has_call_side_effect(a0) and ast.dump(a0) == ast.dump(a1):
                    self_cmps.append((node.lineno, _node_src(lines, node).strip()))
            if func_name in EXEC_CALL_NAMES:
                has_exec = True
                has_assert = True
            if func_name in ("write_text", "write_bytes"):
                has_write = True
            if func_name == "replace":
                has_replace_or_mut = True
            if func_name == "skipTest":
                call_txt = _node_src(lines, node).strip()
                skips.append((node.lineno, call_txt))
            if func_name in ("read_text", "read_bytes") and isinstance(node.func, ast.Attribute):
                recv = node.func.value
                recv_txt = _node_src(lines, recv)
                full_line = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else ""
                is_prod_var = isinstance(recv, ast.Name) and recv.id in prod_path_vars
                if (PROD_PATH_HINT_RE.search(recv_txt) or is_prod_var) and not GENERATED_OR_NON_PROD_RE.search(recv_txt):
                    prod_reads.append((node.lineno, full_line.strip()))

    return dict(
        name=fn.name,
        lineno=fn.lineno,
        end_lineno=getattr(fn, "end_lineno", fn.lineno),
        has_replace_or_mut=has_replace_or_mut,
        has_write=has_write,
        has_exec=has_exec,
        has_assert=has_assert,
        has_strict_guard=has_strict_guard,
        called_names=called_names,
        prod_reads=prod_reads,
        slicing_calls=slicing_calls,
        skips=skips,
        self_cmps=self_cmps,
    )


def verify_test_file(path: Path) -> tuple[list[str], dict]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    tree = ast.parse(text, filename=str(path))
    violations: list[str] = []
    fname = path.name

    # R-TEST-04: Ban working-tree build pollution (ROOT / 'build'), except inside assertRaises checks.
    raises_ranges = _assert_raises_line_ranges(tree)
    for idx, ln in enumerate(lines, 1):
        if re.search(r"\bROOT\s*/\s*['\"]build['\"]", ln):
            if any(lo <= idx <= hi for lo, hi in raises_ranges):
                continue
            violations.append(f"[R-TEST-04] {fname}:{idx}: working-tree temp pollution ({ln.strip()})")

    # Check class-level skip decorators too
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for dec in node.decorator_list:
                dec_txt = _node_src(lines, dec)
                if "unittest.skip(" in dec_txt or dec_txt.strip().startswith("@skip("):
                    violations.append(f"[R-TEST-02] {fname}:{dec.lineno}: unconditional class skip ({dec_txt.strip()})")
                elif "skipUnless" in dec_txt or "skipIf" in dec_txt:
                    if not OS_OR_FIRMWARE_SKIP_RE.search(dec_txt) and not any(t in dec_txt for t in STRICT_ENV_TOKENS):
                        violations.append(
                            f"[R-TEST-02] {fname}:{dec.lineno}: unguarded class skip decorator ({dec_txt.strip()})"
                        )

    funcs: dict[str, dict] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            funcs[node.name] = _collect_func_info(node, lines)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    funcs[f"{node.name}.{item.name}"] = _collect_func_info(item, lines)

    short_map: dict[str, list[dict]] = {}
    for k, info in funcs.items():
        short_map.setdefault(k.split(".")[-1], []).append(info)

    test_count = 0
    mutant_proof_reads = 0
    static_contract_reads = 0

    for key, info in funcs.items():
        short = key.split(".")[-1]
        callees = [h for cname in info["called_names"] for h in short_map.get(cname, [])]
        eff_exec = info["has_exec"] or any(h["has_exec"] for h in callees)
        eff_write = info["has_write"] or any(h["has_write"] for h in callees)
        eff_mut = info["has_replace_or_mut"] or any(h["has_replace_or_mut"] for h in callees)
        eff_assert = info["has_assert"] or any(h["has_assert"] for h in callees)
        eff_strict = info["has_strict_guard"] or any(h["has_strict_guard"] for h in callees)

        if short.startswith("test_"):
            test_count += 1
            if not eff_assert:
                violations.append(f"[R-TEST-03] {fname}:{info['lineno']}: test {key} contains no assertions")

        for ln_no, cmp_txt in info["self_cmps"]:
            violations.append(f"[R-TEST-03] {fname}:{ln_no}: vacuous self-comparison in {key}: {cmp_txt}")

        for ln_no, sl_txt in info["slicing_calls"]:
            violations.append(
                f"[R-TEST-01] {fname}:{ln_no}: banned regex C-function slicing in {key} ({sl_txt}); compile the real TU instead"
            )

        for ln_no, sk_txt in info["skips"]:
            if sk_txt.startswith("unconditional ") or sk_txt.startswith("unguarded "):
                violations.append(f"[R-TEST-02] {fname}:{ln_no}: {sk_txt}")
                continue
            ctx_win = "\n".join(lines[max(0, ln_no - 6):min(len(lines), ln_no + 2)])
            if OS_OR_FIRMWARE_SKIP_RE.search(sk_txt) or OS_OR_FIRMWARE_SKIP_RE.search(ctx_win):
                continue
            if not eff_strict and not any(t in ctx_win for t in STRICT_ENV_TOKENS):
                violations.append(
                    f"[R-TEST-02] {fname}:{ln_no}: unguarded toolchain skipTest in {key} ({sk_txt}); "
                    f"must fail closed under FENESTRA_STRICT_TESTS / FENESTRA_REQUIRE_*"
                )

        for ln_no, rd_txt in info["prod_reads"]:
            ann_win = "\n".join(lines[max(0, ln_no - 3):min(len(lines), ln_no)])
            ann = STATIC_ANNOTATION_RE.search(ann_win)
            if ann:
                if fname not in STATIC_CONTRACT_ALLOWLIST:
                    violations.append(
                        f"[R-TEST-01] {fname}:{ln_no}: static-contract annotation not allowlisted for {fname}"
                    )
                else:
                    static_contract_reads += 1
                continue
            if eff_mut and eff_write and eff_exec:
                mutant_proof_reads += 1
                continue
            violations.append(
                f"[R-TEST-01] {fname}:{ln_no}: production C/ASM/header read in {key} without "
                f"compiled mutant execution proof ({rd_txt})"
            )

    stats = dict(
        file=fname,
        tests=test_count,
        mutant_proof_reads=mutant_proof_reads,
        static_contract_reads=static_contract_reads,
        violations=len(violations),
    )
    return violations, stats


def verify_repo_tests(root: Path) -> dict:
    tests_dir = root / "tests"
    files = sorted(tests_dir.glob("test_*.py"))
    if not files:
        return dict(
            ok=False,
            files_scanned=0,
            total_tests=0,
            violations=["[R-TEST-00] no tests/test_*.py files found"],
            per_file=[],
        )
    all_violations: list[str] = []
    per_file: list[dict] = []
    total_tests = 0
    total_mut_reads = 0
    total_static_reads = 0
    for f in files:
        v, st = verify_test_file(f)
        all_violations.extend(v)
        per_file.append(st)
        total_tests += st["tests"]
        total_mut_reads += st["mutant_proof_reads"]
        total_static_reads += st["static_contract_reads"]
    return dict(
        ok=(len(all_violations) == 0),
        files_scanned=len(files),
        total_tests=total_tests,
        mutant_proof_reads=total_mut_reads,
        static_contract_reads=total_static_reads,
        violation_count=len(all_violations),
        violations=all_violations,
        per_file=per_file,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify Fenestra test suite anti-Maginot quality rules.")
    ap.add_argument("--repo", "--root", dest="root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args(argv)

    report = verify_repo_tests(args.root.resolve())
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")

    if not report["ok"]:
        print(f"TEST QUALITY FAIL: {report['violation_count']} violation(s) across {report['files_scanned']} files")
        for v in report["violations"][:40]:
            print(f"  {v}")
        if len(report["violations"]) > 40:
            print(f"  ... and {len(report['violations']) - 40} more")
        return 1

    print(
        f"TEST QUALITY PASS: files={report['files_scanned']} tests={report['total_tests']} "
        f"mutant_proofs={report['mutant_proof_reads']} static_contracts={report['static_contract_reads']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
