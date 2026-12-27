#!/usr/bin/env python3
"""Mechanical architecture boundary & coupling ratchet verifier (Tier 0).

Enforces Fenestra's 5-layer modularity rules (R-ARCH-01 .. R-ARCH-12) in <2 s
with zero compiler or firmware requirements. Uses a ratchet baseline JSON so CI
stays green on Day 0 while blocking any new coupling, complexity growth,
cross-port copy-paste drift, or unapproved Frozen Loader / Core ABI drift.
"""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import posixpath
import re
import sys


FROZEN_LOADER_C_FILES = (
    "src/card_boot_entry.c",
    "src/card_boot_native.c",
    "src/card_payload.c",
    "src/memory.c",
)

FREESTANDING_SYS_HEADERS = frozenset({
    "stddef.h",
    "stdint.h",
    "stdatomic.h",
    "stdbool.h",
    "stdarg.h",
    "limits.h",
    "float.h",
    "iso646.h",
    "stdalign.h",
})

TARGET_KEYS = ("zr-c110", "zr-c200", "z9-c532", "z9-c533", "z63-c201")

INCLUDE_RE = re.compile(r'^\s*#\s*include\s*([<"])([^>"]+)[>"]', re.M)
IFDEF_RE = re.compile(r"^\s*#\s*(?:if|ifdef|ifndef)\b", re.M)
ASM_RE = re.compile(r"\b(?:__asm__|__asm|asm)\b")
PORT_MACRO_RE = re.compile(r"\b(?:FX_PORT_|FX_C110_|FX_Z9_|FX_Z63_|FX_UNIVERSAL_CORE)\w*")
RAW_ADDR_RE = re.compile(r"\b0x(?:40[0-9a-fA-F]{6}|a0[0-9a-fA-F]{7})(?:[uUlL]*)\b", re.I)
CAMERA_HDR_RE = re.compile(r"^include/fenestra_(?:c110|zr|z9|z63|z8|zf|z50)[a-z0-9_]*\.h$")
CORE_SRC_MARKERS = ("memory.c", "platform.c", "nor_redirect.c", "native_display.c", "native_ui.c", "hooks.c")

CONTROL_KEYWORDS = frozenset({"if", "for", "while", "switch", "return", "sizeof", "else", "do", "typedef"})
CC_TOKEN_RE = re.compile(r"\b(?:if|for|while|case)\b|&&|\|\||\?")
ASM_DIRECTIVE_RE = re.compile(r"\.(?:global|section|p2align|quad|balign)\b")


def strip_c_comments_and_strings(text: str, *, keep_strings: bool = False) -> str:
    """Strip C/C++ comments (and optionally string/char literals) preserving line count."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        if c in ('"', "'"):
            q = c
            if keep_strings:
                out.append(c)
            else:
                out.append(" ")
            i += 1
            while i < n and text[i] != q:
                if text[i] == "\\" and i + 1 < n:
                    if keep_strings:
                        out.append(text[i : i + 2])
                    elif text[i + 1] == "\n":
                        out.append("\n")
                    i += 2
                    continue
                if text[i] == "\n":
                    out.append("\n")
                elif keep_strings:
                    out.append(text[i])
                i += 1
            if i < n:
                if keep_strings:
                    out.append(text[i])
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def strip_c_comments_only(text: str) -> str:
    return strip_c_comments_and_strings(text, keep_strings=True)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def count_sloc(text: str) -> int:
    clean = strip_c_comments_only(text)
    return sum(1 for ln in clean.splitlines() if ln.strip())


def parse_includes(text: str) -> tuple[list[str], list[str]]:
    clean = strip_c_comments_only(text)
    local_incs: list[str] = []
    sys_incs: list[str] = []
    for delim, target in INCLUDE_RE.findall(clean):
        if delim == '"':
            local_incs.append(target)
        else:
            sys_incs.append(target)
    return local_incs, sys_incs


def resolve_local_include(src_rel: str, inc_name: str, repo_files: set[str]) -> str | None:
    parent = Path(src_rel).parent.as_posix()
    candidates = []
    if parent and parent != ".":
        candidates.append(f"{parent}/{inc_name}")
    candidates.append(f"include/{inc_name}")
    candidates.append(f"src/{inc_name}")
    if src_rel.startswith("src/platform/"):
        parts = src_rel.split("/")
        if len(parts) >= 4:
            candidates.append(f"src/platform/{parts[2]}/{inc_name}")
            candidates.append(f"src/platform/common/{inc_name}")
    candidates.append(inc_name)
    for cand in candidates:
        norm = posixpath.normpath(cand)
        if norm in repo_files:
            return norm
    return None


def tarjan_sccs(nodes: list[str], graph: dict[str, list[str]]) -> list[list[str]]:
    index_counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: list[list[str]] = []

    for start in nodes:
        if start in indices:
            continue
        call_stack: list[tuple[str, int]] = [(start, 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, edge_idx = call_stack[-1]
            neighbors = graph.get(v, [])
            if edge_idx < len(neighbors):
                call_stack[-1] = (v, edge_idx + 1)
                w = neighbors[edge_idx]
                if w not in indices:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    if indices[w] < lowlink[v]:
                        lowlink[v] = indices[w]
            else:
                call_stack.pop()
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(comp)
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]
    return sccs


def extract_c_functions(text: str) -> list[dict]:
    """Extract top-level C function definitions with line counts and McCabe CC."""
    clean = strip_c_comments_and_strings(text, keep_strings=False)
    lines = clean.splitlines()
    funcs: list[dict] = []
    depth = 0
    in_fn = False
    fn_name = ""
    fn_start = 0
    fn_lines: list[str] = []
    sig_buf: list[tuple[int, str]] = []

    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if depth == 0:
            if stripped and not stripped.startswith("#"):
                sig_buf.append((lineno, line))
                if len(sig_buf) > 24:
                    sig_buf.pop(0)
            elif not stripped:
                pass
        opens = line.count("{")
        closes = line.count("}")

        if depth == 0 and opens > 0:
            # Locate the opening brace in accumulated signature text
            joined = "\n".join(s for _, s in sig_buf)
            brace_pos = joined.find("{")
            prefix = joined[:brace_pos].strip() if brace_pos != -1 else ""
            # Candidate function: ends with ')' and does not start with struct/enum/union/typedef or have '='
            if prefix.endswith(")") and "=" not in prefix.split("(")[0]:
                # Walk backwards from final ')' to matching '('
                pdepth = 0
                open_p = -1
                for idx in range(len(prefix) - 1, -1, -1):
                    ch = prefix[idx]
                    if ch == ")":
                        pdepth += 1
                    elif ch == "(":
                        pdepth -= 1
                        if pdepth == 0:
                            open_p = idx
                            break
                if open_p > 0:
                    head = prefix[:open_p].rstrip()
                    m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*$", head)
                    if m and m.group(1) not in CONTROL_KEYWORDS:
                        before_name = head[: m.start()].strip()
                        if not re.match(r"^(?:typedef|struct|enum|union)\b", before_name):
                            in_fn = True
                            fn_name = m.group(1)
                            fn_start = sig_buf[0][0]
                            fn_lines = [line]
            sig_buf.clear()
        elif in_fn:
            fn_lines.append(line)

        depth += opens - closes
        if depth < 0:
            depth = 0
        if in_fn and depth == 0:
            body = "\n".join(fn_lines)
            cc = 1 + len(CC_TOKEN_RE.findall(body))
            funcs.append({
                "name": fn_name,
                "start_line": fn_start,
                "end_line": lineno,
                "lines": lineno - fn_start + 1,
                "cc": cc,
            })
            in_fn = False
            fn_lines = []
    return funcs


def parse_public_sdk_headers(repo: Path) -> list[str]:
    export_py = repo / "host/export_sdk.py"
    if not export_py.is_file():
        return []
    tree = ast.parse(export_py.read_text(encoding="utf-8", errors="replace"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "PUBLIC_SDK_HEADERS":
                    val = ast.literal_eval(node.value)
                    return sorted(str(x) for x in val)
    return []


def parse_core_sources_module(repo: Path) -> tuple[list[str], list[str]]:
    """Load canonical CORE_SHARED_SOURCES and PORT_COMMON_SOURCES from host/core_sources.py."""
    cs_path = repo / "host/core_sources.py"
    if cs_path.is_file():
        import importlib.util
        spec = importlib.util.spec_from_file_location("_fenestra_core_sources_audit", cs_path)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            shared = sorted(str(x) for x in getattr(mod, "CORE_SHARED_SOURCES", ()))
            port_common = sorted(str(x) for x in getattr(mod, "PORT_COMMON_SOURCES", ()))
            return shared, port_common
    return [], []


def parse_core_shared_sources(repo: Path) -> list[str]:
    shared, _ = parse_core_sources_module(repo)
    if shared:
        return shared
    p = repo / "host/build_card_fenestra.py"
    if p.is_file():
        txt = p.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"SHARED\s*=\s*tuple\(\s*'src/'\s*\+\s*\w+\s+for\s+\w+\s+in\s+'''(.*?)'''\.split\(\)\s*\)", txt, re.S)
        if m:
            return sorted(f"src/{name}" for name in m.group(1).split())
    return []


def split_top_level_commas(body: str) -> list[str]:
    items: list[str] = []
    cur: list[str] = []
    depth = 0
    for ch in body:
        if ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            tok = "".join(cur).strip()
            if tok:
                items.append(tok)
            cur = []
        else:
            cur.append(ch)
    tok = "".join(cur).strip()
    if tok:
        items.append(tok)
    return items


def parse_core_abi_lock(repo: Path) -> dict:
    core_port_c = repo / "src/core_port.c"
    core_port_h = repo / "include/fenestra_core_port.h"
    abi_ver = None
    import_count = None
    if core_port_h.is_file():
        htxt = strip_c_comments_only(core_port_h.read_text(encoding="utf-8", errors="replace"))
        m = re.search(r"^\s*#\s*define\s+FX_CORE_PORT_ABI\s+(\d+)", htxt, re.M)
        if m:
            abi_ver = int(m.group(1))
        m2 = re.search(r"^\s*#\s*define\s+FX_CORE_PORT_IMPORT_COUNT\s+(\d+)", htxt, re.M)
        if m2:
            import_count = int(m2.group(1))
    entries: list[str] = []
    if core_port_c.is_file():
        ctxt = strip_c_comments_only(core_port_c.read_text(encoding="utf-8", errors="replace"))
        m = re.search(r"fx_core_abi_descriptor\s*\[\s*\]\s*=\s*\{(.*?)\}\s*;", ctxt, re.S)
        if m:
            raw_items = split_top_level_commas(m.group(1))
            entries = [re.sub(r"\s+", " ", item).strip() for item in raw_items]
    digest_payload = json.dumps(
        {"abi": abi_ver, "import_count": import_count, "entries": entries},
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "abi": abi_ver,
        "import_count": import_count,
        "descriptor_word_count": len(entries),
        "descriptor_tokens_sha256": sha256_bytes(digest_payload),
    }


def normalize_port_line(line: str) -> str:
    s = re.sub(r"\b(?:fx|FX|Fx)_(?:c110|zr|z9|z63|z6iii|z8|zf|z50)_", "fx_CAM_", line, flags=re.I)
    s = re.sub(r"\b(?:Fx)(?:C110|Zr|Z9|Z63|Z6iii|Z8|Zf|Z50)", "FxCAM", s)
    s = re.sub(r"\b(?:c110|z9|z63)\b", "CAM", s, flags=re.I)
    s = re.sub(r"0x[0-9a-fA-F]+", "0xHEX", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def compute_port_shingles(repo: Path, cam_dir: str) -> set[tuple[str, ...]]:
    base = repo / "src/platform" / cam_dir
    shingles: set[tuple[str, ...]] = set()
    if not base.is_dir():
        return shingles
    for p in sorted(base.rglob("*")):
        if not p.is_file() or p.suffix not in (".c", ".h", ".S"):
            continue
        clean = strip_c_comments_only(p.read_text(encoding="utf-8", errors="replace"))
        norm_lines = [normalize_port_line(ln) for ln in clean.splitlines()]
        norm_lines = [ln for ln in norm_lines if len(ln) >= 6]
        for i in range(0, max(0, len(norm_lines) - 4)):
            shingles.add(tuple(norm_lines[i : i + 5]))
    return shingles


def collect_repo_code_files(repo: Path) -> list[str]:
    files: list[str] = []
    for sub in ("include", "src", "linux"):
        root = repo / sub
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix in (".c", ".h", ".S", ".inc"):
                files.append(p.relative_to(repo).as_posix())
    return files


def scan_host_codegen(repo: Path) -> tuple[int, dict[str, int]]:
    make_port_lines = 0
    codegen_funcs: dict[str, int] = {}
    for p in sorted((repo / "host").glob("*.py")):
        rel = p.relative_to(repo).as_posix()
        txt = p.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(txt)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.end_lineno is not None:
                fn_lines = node.end_lineno - node.lineno + 1
                if rel == "host/build_card_fenestra.py" and node.name == "make_port_source":
                    make_port_lines = fn_lines
                # Count string constants with assembly directives or #include
                asm_hits = 0
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        if ASM_DIRECTIVE_RE.search(sub.value) or '#include "' in sub.value:
                            asm_hits += 1
                if asm_hits >= 3:
                    codegen_funcs[f"{rel}::{node.name}"] = fn_lines
    return make_port_lines, dict(sorted(codegen_funcs.items()))


def detect_default_layer2_pure(repo: Path, code_files: list[str], texts: dict[str, str], graph: dict[str, list[str]]) -> list[str]:
    """Identify all current pure Layer-2 .c files (zero asm, zero native/port macros/headers)."""
    pure: list[str] = []
    for rel in code_files:
        if not rel.startswith("src/") or not rel.endswith(".c") or rel.startswith("src/platform/"):
            continue
        txt = texts[rel]
        clean = strip_c_comments_and_strings(txt, keep_strings=False)
        incs = graph.get(rel, [])
        if ASM_RE.search(clean) or PORT_MACRO_RE.search(clean):
            continue
        bad_inc = any(
            x.endswith("core_port_profiles.h")
            or x.endswith("card_boot_native.h")
            or Path(x).name.startswith(("fenestra_native_", "native_", "platform_"))
            for x in incs
        )
        if bad_inc:
            continue
        if Path(rel).name.startswith(("native_", "core_port", "card_port", "card_boot", "platform_native", "resident_native", "extensions_native")):
            continue
        # Also skip files that include .inc files (impure/monolithic)
        if any(x.endswith(".inc") for x in incs):
            continue
        pure.append(rel)
    return sorted(pure)


def analyze_repo(repo: Path, baseline: dict | None = None) -> dict:
    code_files = collect_repo_code_files(repo)
    code_set = set(code_files)
    texts: dict[str, str] = {}
    raw_bytes: dict[str, bytes] = {}
    for rel in code_files:
        b = (repo / rel).read_bytes()
        raw_bytes[rel] = b
        texts[rel] = b.decode("utf-8", errors="replace")

    graph: dict[str, list[str]] = {}
    sys_includes: dict[str, list[str]] = {}
    unresolved_local: dict[str, list[str]] = {}
    for rel in code_files:
        local_incs, sys_incs = parse_includes(texts[rel])
        resolved: list[str] = []
        unres: list[str] = []
        for inc in local_incs:
            target = resolve_local_include(rel, inc, code_set)
            if target is not None:
                resolved.append(target)
            else:
                unres.append(inc)
        graph[rel] = sorted(set(resolved))
        sys_includes[rel] = sorted(set(sys_incs))
        if unres:
            unresolved_local[rel] = unres

    # R-ARCH-01: Tarjan SCCs
    sccs = tarjan_sccs(code_files, graph)
    cycles = [sorted(c) for c in sccs if len(c) > 1]
    for node in code_files:
        if node in graph.get(node, []):
            cycles.append([node, node])

    # R-ARCH-02: Public SDK closure
    sdk_headers = parse_public_sdk_headers(repo)
    sdk_set = set(sdk_headers)
    sdk_leaks: list[str] = []
    for hdr in sdk_headers:
        if hdr not in code_set:
            sdk_leaks.append(f"{hdr}: missing from repo")
            continue
        for dep in graph.get(hdr, []):
            if dep not in sdk_set:
                sdk_leaks.append(f"{hdr} -> {dep}")
        for sdep in sys_includes.get(hdr, []):
            if sdep not in FREESTANDING_SYS_HEADERS:
                sdk_leaks.append(f"{hdr} -> <{sdep}> (non-freestanding)")

    # R-ARCH-04: Frozen loader SHA-256 & transitive header closure
    frozen_hashes: dict[str, str] = {}
    for lf in FROZEN_LOADER_C_FILES:
        p = repo / lf
        frozen_hashes[lf] = sha256_bytes(p.read_bytes()) if p.is_file() else "MISSING"
    visited: set[str] = set(FROZEN_LOADER_C_FILES)
    queue = list(FROZEN_LOADER_C_FILES)
    while queue:
        cur = queue.pop(0)
        for nxt in graph.get(cur, []):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    closure_headers = sorted(visited - set(FROZEN_LOADER_C_FILES))
    closure_hashes = {h: sha256_bytes(raw_bytes[h]) for h in closure_headers if h in raw_bytes}

    # R-ARCH-03: Layer DAG & R-ARCH-13: Thin-Port Zero Shared Runtime
    core_shared_list, port_common_list = parse_core_sources_module(repo)
    core_shared = set(core_shared_list) | {"src/core_port.c"}
    core_loader_includes: list[str] = []
    core_platform_includes: list[str] = []
    for cf in sorted(core_shared):
        if cf not in graph:
            continue
        for dep in graph[cf]:
            if dep == "src/card_boot_native.h":
                core_loader_includes.append(f"{cf} -> {dep}")
            if (dep.startswith("src/platform/") and not dep.startswith("src/platform/common/")) or CAMERA_HDR_RE.match(dep):
                core_platform_includes.append(f"{cf} -> {dep}")

    include_to_src: list[str] = []
    camera_headers_in_include: list[str] = []
    for rel in code_files:
        if rel.startswith("include/"):
            if CAMERA_HDR_RE.match(rel):
                camera_headers_in_include.append(rel)
            for dep in graph.get(rel, []):
                if dep.startswith("src/"):
                    include_to_src.append(f"{rel} -> {dep}")

    layer2_files = (
        list(baseline["layer2_pure_files"])
        if baseline and "layer2_pure_files" in baseline
        else detect_default_layer2_pure(repo, code_files, texts, graph)
    )
    layer2_violations: list[str] = []
    for rel in layer2_files:
        if rel not in texts:
            continue
        clean = strip_c_comments_and_strings(texts[rel], keep_strings=False)
        if ASM_RE.search(clean):
            layer2_violations.append(f"{rel}: contains inline assembly")
        m_mac = PORT_MACRO_RE.search(clean)
        if m_mac:
            layer2_violations.append(f"{rel}: references port/core macro {m_mac.group(0)}")
        for dep in graph.get(rel, []):
            bname = Path(dep).name
            if bname in ("core_port_profiles.h", "card_boot_native.h") or bname.startswith(("fenestra_native_", "native_", "platform_")):
                layer2_violations.append(f"{rel}: includes impure header {dep}")

    # R-ARCH-05: C -> .inc merges
    c_inc_merges: list[str] = []
    for rel in code_files:
        if rel.endswith(".c"):
            for dep in graph.get(rel, []):
                if dep.endswith(".inc"):
                    c_inc_merges.append(f"{rel} -> {dep}")

    # R-ARCH-06: File & function complexity metrics
    complexity_metrics: dict[str, dict] = {}
    for rel in code_files:
        if not rel.endswith(".c"):
            continue
        txt = texts[rel]
        sloc = count_sloc(txt)
        ifdefs = len(IFDEF_RE.findall(strip_c_comments_only(txt)))
        fan_out = len(graph.get(rel, []))
        funcs = extract_c_functions(txt)
        max_fn_lines = max((f["lines"] for f in funcs), default=0)
        max_fn_cc = max((f["cc"] for f in funcs), default=0)
        max_fn_name = max(funcs, key=lambda f: f["lines"])["name"] if funcs else ""
        max_cc_name = max(funcs, key=lambda f: f["cc"])["name"] if funcs else ""
        complexity_metrics[rel] = {
            "sloc": sloc,
            "ifdefs": ifdefs,
            "fan_out": fan_out,
            "max_fn_lines": max_fn_lines,
            "max_fn_lines_name": max_fn_name,
            "max_fn_cc": max_fn_cc,
            "max_fn_cc_name": max_cc_name,
        }

    # R-ARCH-07: Cross-Port copy-paste overlap
    plat_root = repo / "src/platform"
    cams = sorted(
        p.name for p in plat_root.iterdir() if p.is_dir() and p.name != "common"
    ) if plat_root.is_dir() else []
    shingles_by_cam = {c: compute_port_shingles(repo, c) for c in cams}
    port_overlaps: dict[str, float] = {}
    for i in range(len(cams)):
        for j in range(i + 1, len(cams)):
            a, b = cams[i], cams[j]
            sa, sb = shingles_by_cam[a], shingles_by_cam[b]
            denom = min(len(sa), len(sb))
            pct = round((len(sa & sb) / denom) * 100.0, 2) if denom else 0.0
            port_overlaps[f"{a}__{b}"] = pct

    # R-ARCH-08: Single source of truth for target dicts & Core source lists
    target_dict_files: list[str] = []
    core_list_files: list[str] = []
    for sub in ("host", "emulation"):
        d = repo / sub
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.py")):
            rel = p.relative_to(repo).as_posix()
            txt = p.read_text(encoding="utf-8", errors="replace")
            hits = sum(1 for tk in TARGET_KEYS if f"'{tk}'" in txt or f'"{tk}"' in txt)
            if hits >= 2:
                target_dict_files.append(rel)
            if sub == "host":
                marker_hits = sum(1 for m in CORE_SRC_MARKERS if m in txt)
                if marker_hits >= 4:
                    core_list_files.append(rel)

    # R-ARCH-09: Core ABI lock & fxi_ filter check
    abi_lock = parse_core_abi_lock(repo)
    bcf_path = repo / "host/build_card_fenestra.py"
    bcf_txt = bcf_path.read_text(encoding="utf-8", errors="replace") if bcf_path.is_file() else ""
    has_fxi_filter = "startswith('fxi_')" in bcf_txt or 'startswith("fxi_")' in bcf_txt

    # R-ARCH-10: Camera-private header isolation
    cam_hdr_leaks: list[str] = []
    for rel, deps in graph.items():
        for dep in deps:
            if dep.startswith("src/platform/"):
                parts = dep.split("/")
                if len(parts) >= 4 and parts[2] != "common" and dep.endswith(".h"):
                    cam_prefix = f"src/platform/{parts[2]}/"
                    if not rel.startswith(cam_prefix):
                        cam_hdr_leaks.append(f"{rel} -> {dep}")

    # R-ARCH-11: Raw firmware addresses in Port logic
    common_raw_addrs: dict[str, int] = {}
    cam_logic_raw_addrs: dict[str, int] = {}
    for rel in code_files:
        if not rel.startswith("src/platform/") or not rel.endswith(".c"):
            continue
        clean = strip_c_comments_and_strings(texts[rel], keep_strings=False)
        cnt = len(RAW_ADDR_RE.findall(clean))
        if cnt == 0:
            continue
        if rel.startswith("src/platform/common/"):
            common_raw_addrs[rel] = cnt
        elif not Path(rel).name.endswith("_profile.c"):
            cam_logic_raw_addrs[rel] = cnt

    # R-ARCH-12: Host string-codegen cap
    make_port_lines, host_codegen_funcs = scan_host_codegen(repo)

    return {
        "file_count": len(code_files),
        "cycles": cycles,
        "sdk_header_count": len(sdk_headers),
        "sdk_leaks": sdk_leaks,
        "layer2_pure_files": layer2_files,
        "layer2_violations": layer2_violations,
        "core_loader_includes": sorted(core_loader_includes),
        "core_platform_includes": sorted(core_platform_includes),
        "include_to_src": sorted(include_to_src),
        "camera_headers_in_include": sorted(camera_headers_in_include),
        "frozen_loader_hashes": frozen_hashes,
        "frozen_loader_closure_headers": closure_headers,
        "frozen_loader_closure_hashes": closure_hashes,
        "c_inc_merges": sorted(c_inc_merges),
        "complexity_metrics": complexity_metrics,
        "port_overlaps": port_overlaps,
        "target_dict_files": sorted(target_dict_files),
        "core_list_files": sorted(core_list_files),
        "core_abi_lock": abi_lock,
        "has_fxi_filter": has_fxi_filter,
        "cam_hdr_leaks": sorted(cam_hdr_leaks),
        "common_raw_addrs": common_raw_addrs,
        "cam_logic_raw_addrs": cam_logic_raw_addrs,
        "make_port_source_lines": make_port_lines,
        "host_codegen_funcs": host_codegen_funcs,
        "port_common_sources": port_common_list,
    }


def steady_state_limit(rel: str, limits: dict) -> dict:
    if rel.startswith("src/platform/"):
        sloc_lim = limits["port_sloc"]
    elif rel.startswith("linux/"):
        sloc_lim = limits["linux_sloc"]
    else:
        sloc_lim = limits["core_sloc"]
    return {
        "sloc": sloc_lim,
        "ifdefs": limits["max_ifdefs"],
        "fan_out": limits["max_fan_out"],
        "max_fn_lines": limits["max_fn_lines"],
        "max_fn_cc": limits["max_fn_cc"],
    }


def build_baseline(metrics: dict) -> dict:
    limits = {
        "core_sloc": 600,
        "port_sloc": 500,
        "linux_sloc": 500,
        "max_fn_lines": 100,
        "max_fn_cc": 40,
        "max_ifdefs": 15,
        "max_fan_out": 20,
        "port_overlap_pct": 10.0,
        "make_port_source_target_lines": 80,
    }
    grandfathered_complexity: dict[str, dict] = {}
    for rel, m in sorted(metrics["complexity_metrics"].items()):
        lim = steady_state_limit(rel, limits)
        exceed = {}
        for k in ("sloc", "ifdefs", "fan_out", "max_fn_lines", "max_fn_cc"):
            if m[k] > lim[k]:
                exceed[k] = m[k]
        if exceed:
            grandfathered_complexity[rel] = exceed

    return {
        "schema_version": 1,
        "complexity_limits": limits,
        "layer2_pure_files": metrics["layer2_pure_files"],
        "allowed_core_loader_includes": metrics["core_loader_includes"],
        "grandfathered_camera_headers": metrics["camera_headers_in_include"],
        "frozen_loader_c_sha256": metrics["frozen_loader_hashes"],
        "frozen_loader_closure_headers": metrics["frozen_loader_closure_headers"],
        "frozen_loader_closure_sha256": metrics["frozen_loader_closure_hashes"],
        "grandfathered_c_inc_merges": metrics["c_inc_merges"],
        "grandfathered_complexity": grandfathered_complexity,
        "grandfathered_port_overlaps": metrics["port_overlaps"],
        "grandfathered_target_dict_files": metrics["target_dict_files"],
        "grandfathered_core_source_list_files": metrics["core_list_files"],
        "core_abi_lock": metrics["core_abi_lock"],
        "enforce_fxi_filter": metrics["has_fxi_filter"],
        "grandfathered_port_raw_addrs": metrics["cam_logic_raw_addrs"],
        "make_port_source_max_lines": metrics["make_port_source_lines"],
        "grandfathered_host_codegen_funcs": metrics["host_codegen_funcs"],
    }


def evaluate_rules(
    metrics: dict,
    baseline: dict,
    *,
    allow_loader_change: bool = False,
    allow_loader_closure_change: bool = False,
    allow_abi_change: bool = False,
) -> tuple[list[dict], list[str]]:
    violations: list[dict] = []
    ratchet_hints: list[str] = []

    def fail(rule: str, target: str, msg: str) -> None:
        violations.append({"rule": rule, "target": target, "message": msg})

    # R-ARCH-01: Include cycles
    for cyc in metrics["cycles"]:
        fail("R-ARCH-01", " -> ".join(cyc), "include cycle detected")

    # R-ARCH-02: Public SDK closure
    for leak in metrics["sdk_leaks"]:
        fail("R-ARCH-02", leak, "public SDK header includes non-public or non-freestanding header")

    # R-ARCH-03: Layer DAG
    for v in metrics["layer2_violations"]:
        fail("R-ARCH-03", v.split(":")[0], f"Layer 2 purity violation: {v}")
    allowed_cl = set(baseline.get("allowed_core_loader_includes", []))
    for edge in metrics["core_loader_includes"]:
        if edge not in allowed_cl:
            fail("R-ARCH-03", edge, "Core must not include card_boot_native.h")
    if len(metrics["core_loader_includes"]) < len(allowed_cl):
        ratchet_hints.append("R-ARCH-03: allowed_core_loader_includes can be tightened")
    for edge in metrics["core_platform_includes"]:
        fail("R-ARCH-03", edge, "Core must not include Port or camera-private header")
    for edge in metrics["include_to_src"]:
        fail("R-ARCH-03", edge, "global include/ header must not include src/ internal header")
    allowed_cam_hdrs = set(baseline.get("grandfathered_camera_headers", []))
    for hdr in metrics["camera_headers_in_include"]:
        if hdr not in allowed_cam_hdrs:
            fail("R-ARCH-03", hdr, "new camera-private header in global include/ is prohibited")
    if len(metrics["camera_headers_in_include"]) < len(allowed_cam_hdrs):
        ratchet_hints.append("R-ARCH-03: grandfathered_camera_headers can be tightened")

    # R-ARCH-04: Frozen Loader guard
    if not allow_loader_change:
        for lf, expected_sha in baseline.get("frozen_loader_c_sha256", {}).items():
            actual_sha = metrics["frozen_loader_hashes"].get(lf)
            if actual_sha != expected_sha:
                fail("R-ARCH-04", lf, f"Frozen Card Loader file modified ({actual_sha} != {expected_sha})")
    base_closure = set(baseline.get("frozen_loader_closure_headers", []))
    actual_closure = set(metrics["frozen_loader_closure_headers"])
    added_closure = sorted(actual_closure - base_closure)
    for h in added_closure:
        fail("R-ARCH-04", h, "Frozen Card Loader transitive header closure grew")
    if len(actual_closure) < len(base_closure):
        ratchet_hints.append("R-ARCH-04: frozen_loader_closure_headers shrank and can be tightened")
    if not allow_loader_closure_change:
        base_ch = baseline.get("frozen_loader_closure_sha256", {})
        for h, actual_sha in metrics["frozen_loader_closure_hashes"].items():
            if h in base_ch and actual_sha != base_ch[h]:
                fail(
                    "R-ARCH-04",
                    h,
                    "Frozen Card Loader closure header changed; run host/verify_frozen_loader.py "
                    "and pass --allow-loader-closure-change only after verifying byte-identical loader_sha256",
                )

    # R-ARCH-05: No new C .inc merges
    allowed_incs = set(baseline.get("grandfathered_c_inc_merges", []))
    for edge in metrics["c_inc_merges"]:
        if edge not in allowed_incs:
            fail("R-ARCH-05", edge, "new C .inc textual merge is prohibited")
    if len(metrics["c_inc_merges"]) < len(allowed_incs):
        ratchet_hints.append("R-ARCH-05: grandfathered_c_inc_merges can be tightened")

    # R-ARCH-06: File & function complexity ratchet
    limits = baseline["complexity_limits"]
    gf_comp = baseline.get("grandfathered_complexity", {})
    for rel, m in sorted(metrics["complexity_metrics"].items()):
        lim = steady_state_limit(rel, limits)
        gf = gf_comp.get(rel, {})
        for k in ("sloc", "ifdefs", "fan_out", "max_fn_lines", "max_fn_cc"):
            ceil_val = gf.get(k, lim[k])
            if m[k] > ceil_val:
                extra = ""
                if k == "max_fn_lines":
                    extra = f" ({m['max_fn_lines_name']})"
                elif k == "max_fn_cc":
                    extra = f" ({m['max_fn_cc_name']})"
                fail("R-ARCH-06", rel, f"{k}={m[k]}{extra} exceeds ceiling {ceil_val}")
            elif k in gf and m[k] < gf[k]:
                ratchet_hints.append(f"R-ARCH-06: {rel} {k} improved {gf[k]} -> {m[k]}")

    # R-ARCH-07: Cross-Port copy-paste drift
    steady_overlap = float(limits.get("port_overlap_pct", 10.0))
    gf_overlaps = baseline.get("grandfathered_port_overlaps", {})
    for pair, pct in sorted(metrics["port_overlaps"].items()):
        ceil_pct = float(gf_overlaps.get(pair, steady_overlap))
        if pct > ceil_pct:
            fail("R-ARCH-07", pair, f"normalized 5-line shingle overlap {pct:.2f}% exceeds ceiling {ceil_pct:.2f}%")
        elif pair in gf_overlaps and pct + 0.5 < ceil_pct:
            ratchet_hints.append(f"R-ARCH-07: {pair} overlap improved {ceil_pct:.2f}% -> {pct:.2f}%")

    # R-ARCH-08: Single source of truth for target dicts & Core source lists
    gf_tdicts = set(baseline.get("grandfathered_target_dict_files", []))
    for f in metrics["target_dict_files"]:
        if f not in gf_tdicts:
            fail("R-ARCH-08", f, "new hardcoded multi-target dictionary outside profile registry")
    if len(metrics["target_dict_files"]) < len(gf_tdicts):
        ratchet_hints.append("R-ARCH-08: grandfathered_target_dict_files can be tightened")

    gf_core_lists = set(baseline.get("grandfathered_core_source_list_files", []))
    for f in metrics["core_list_files"]:
        if f not in gf_core_lists:
            fail("R-ARCH-08", f, "duplicate Core SHARED source list definition")
    if len(metrics["core_list_files"]) < len(gf_core_lists):
        ratchet_hints.append("R-ARCH-08: grandfathered_core_source_list_files can be tightened")

    # R-ARCH-09: Core ABI lock & fxi_ export filter
    if not allow_abi_change:
        exp_abi = baseline.get("core_abi_lock", {})
        act_abi = metrics["core_abi_lock"]
        for k in ("abi", "import_count", "descriptor_word_count", "descriptor_tokens_sha256"):
            if act_abi.get(k) != exp_abi.get(k):
                fail("R-ARCH-09", "src/core_port.c", f"Core ABI lock {k} changed ({act_abi.get(k)} != {exp_abi.get(k)})")
    if baseline.get("enforce_fxi_filter", False) and not metrics["has_fxi_filter"]:
        fail("R-ARCH-09", "host/build_card_fenestra.py", "fxi_* internal linkage export filter missing")

    # R-ARCH-10: Camera-private header isolation
    for leak in metrics["cam_hdr_leaks"]:
        fail("R-ARCH-10", leak, "camera-private header included outside its own camera directory")

    # R-ARCH-11: Port raw-address hygiene
    for rel, cnt in sorted(metrics["common_raw_addrs"].items()):
        fail("R-ARCH-11", rel, f"src/platform/common/ contains {cnt} raw firmware hex address(es)")
    gf_addrs = baseline.get("grandfathered_port_raw_addrs", {})
    for rel, cnt in sorted(metrics["cam_logic_raw_addrs"].items()):
        ceil_cnt = int(gf_addrs.get(rel, 0))
        if cnt > ceil_cnt:
            fail("R-ARCH-11", rel, f"raw firmware hex addresses {cnt} exceeds ceiling {ceil_cnt}")
        elif rel in gf_addrs and cnt < ceil_cnt:
            ratchet_hints.append(f"R-ARCH-11: {rel} raw addresses improved {ceil_cnt} -> {cnt}")

    # R-ARCH-12: Host string-codegen cap
    max_mp = int(baseline.get("make_port_source_max_lines", 0))
    act_mp = metrics["make_port_source_lines"]
    if act_mp > max_mp:
        fail("R-ARCH-12", "host/build_card_fenestra.py::make_port_source", f"length {act_mp} exceeds ceiling {max_mp}")
    elif act_mp < max_mp:
        ratchet_hints.append(f"R-ARCH-12: make_port_source improved {max_mp} -> {act_mp}")
    gf_cg = baseline.get("grandfathered_host_codegen_funcs", {})
    for fn, ln in sorted(metrics["host_codegen_funcs"].items()):
        if fn not in gf_cg:
            fail("R-ARCH-12", fn, f"new host multi-line C/asm string codegen emitter ({ln} lines)")
        elif ln > gf_cg[fn]:
            fail("R-ARCH-12", fn, f"host codegen emitter grew {gf_cg[fn]} -> {ln} lines")

    # R-ARCH-13: True binary thin-port invariant (PORT_COMMON_SOURCES == ())
    for psrc in metrics.get("port_common_sources", []):
        fail("R-ARCH-13", psrc, "PORT_COMMON_SOURCES must be empty (all shared runtime lives in BOOT.BIN)")

    return violations, sorted(set(ratchet_hints))


REQUIRED_CORE_LIVE_CALLS = (
    "fx_ptp_attach_buffers",
    "fx_ptp_detach_buffers",
    "fx_observation_request",
    "fx_port_observation_request",
    "fx_safe_format_handle",
    "fx_nvm_virtual_activate",
    "fx_port_ptp_ensure_buffers",
    "fx_port_ptp_try_detach_buffers",
    "fx_port_ptp_set_enabled",
    "fx_about_select_easter_egg",
)

ALLOWED_PORT_LOCAL_FUNCS = frozenset({
    "fx_z63_current_page",
    "enable_target",
})


def check_binary_ratchets(core_elf: Path, port_bins_and_elfs: list[tuple[Path, Path]]) -> list[dict]:
    """Scale-1 anti-blindspot ELF/binary audit: zero dead advertised Core APIs, <=25 imports, <=32 KiB thin Ports."""
    import struct
    import subprocess
    issues: list[dict] = []
    port_hdr = struct.Struct("<4I32s32s8I4Q")
    if not core_elf.is_file():
        return [{"rule": "R-BIN-01", "target": str(core_elf), "message": "Core ELF missing"}]
    dis = subprocess.check_output(["llvm-objdump", "-d", str(core_elf)], text=True)
    for sym in REQUIRED_CORE_LIVE_CALLS:
        if not re.search(rf"\b(?:bl|b)\s+.*<{re.escape(sym)}>", dis):
            issues.append({"rule": "R-BIN-01", "target": sym, "message": "advertised Core API has 0 live call sites in BOOT.BIN"})
    for port_bin, port_elf in port_bins_and_elfs:
        if not port_bin.is_file() or not port_elf.is_file():
            issues.append({"rule": "R-BIN-02", "target": str(port_bin), "message": "Port binary or ELF missing"})
            continue
        raw_bin = port_bin.read_bytes()
        pbytes = len(raw_bin)
        if pbytes > 32768:
            issues.append({"rule": "R-BIN-02", "target": port_bin.name, "message": f"port_bytes={pbytes} exceeds 32768 B ratchet"})
        if pbytes < port_hdr.size:
            issues.append({"rule": "R-BIN-02", "target": port_bin.name, "message": f"port_bytes={pbytes} shorter than v4 header"})
        else:
            hdr = port_hdr.unpack_from(raw_bin)
            magic, abi, hdr_sz = hdr[0], hdr[1], hdr[2]
            import_count = hdr[11]
            if magic != 0x31504E46 or abi != 4 or hdr_sz != port_hdr.size:
                issues.append({"rule": "R-BIN-02", "target": port_bin.name, "message": f"unexpected port header magic={magic:#x} abi={abi} size={hdr_sz}"})
            if import_count > 25:
                issues.append({"rule": "R-BIN-02", "target": port_bin.name, "message": f"port_core_imports={import_count} exceeds 25 ratchet"})
        nm = subprocess.check_output(["llvm-nm", "--defined-only", "--print-size", str(port_elf)], text=True)
        for line in nm.splitlines():
            parts = line.split()
            if len(parts) < 3 or parts[-2] not in ("T", "t"):
                continue
            sym = parts[-1]
            sym_size = int(parts[1], 16) if len(parts) == 4 else 0
            if sym_size > 12 and sym not in ALLOWED_PORT_LOCAL_FUNCS:
                issues.append({"rule": "R-BIN-03", "target": f"{port_elf.name}:{sym}", "message": f"non-stub C function ({sym_size} B) linked into thin Port"})
    return issues


def default_repo_root() -> Path:
    cand = Path(__file__).resolve().parents[1]
    if (cand / "include").is_dir() and (cand / "src").is_dir():
        return cand
    return Path.cwd()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify Fenestra 5-layer architecture boundaries (R-ARCH-01..12).")
    ap.add_argument("--repo", type=Path, default=default_repo_root(), help="Path to Fenestra repository root.")
    ap.add_argument(
        "--baseline",
        type=Path,
        default=Path(__file__).resolve().parent / "architecture_baseline.json",
        help="Path to ratchet baseline JSON.",
    )
    ap.add_argument("--json-out", type=Path, default=None, help="Optional JSON report output path.")
    ap.add_argument("--write-baseline", action="store_true", help="Generate/overwrite baseline JSON from current repo.")
    ap.add_argument("--ratchet-check", action="store_true", help="Fail if any grandfathered ceiling can be tightened.")
    ap.add_argument("--allow-loader-change", action="store_true", help="Permit changes to the 4 frozen loader .c files.")
    ap.add_argument("--allow-loader-closure-change", action="store_true", help="Permit edits to the 20 loader closure headers.")
    ap.add_argument("--allow-abi-change", action="store_true", help="Permit intentional Track-C Core ABI descriptor changes.")
    ap.add_argument("--core-elf", type=Path, default=None, help="Optional Core main.elf for Scale-1 live-call audit.")
    ap.add_argument("--port-pair", action="append", default=[], metavar="PORT_BIN:PORT_ELF",
                    help="Optional Port binary:ELF pair(s) for Scale-1 thin-port binary ratchet audit.")
    args = ap.parse_args(argv)

    repo = args.repo.resolve()
    if not (repo / "include").is_dir() or not (repo / "src").is_dir():
        print(f"ERROR: invalid repo root (missing include/ or src/): {repo}", file=sys.stderr)
        return 2

    if args.write_baseline:
        metrics = analyze_repo(repo, baseline=None)
        base = build_baseline(metrics)
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(json.dumps(base, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(
            f"WROTE baseline {args.baseline.name}: files={metrics['file_count']} "
            f"layer2={len(base['layer2_pure_files'])} closure={len(base['frozen_loader_closure_headers'])} "
            f"abi_words={base['core_abi_lock']['descriptor_word_count']}"
        )
        return 0

    if not args.baseline.is_file():
        print(f"ERROR: baseline file not found: {args.baseline}", file=sys.stderr)
        return 2

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    metrics = analyze_repo(repo, baseline=baseline)
    violations, ratchet_hints = evaluate_rules(
        metrics,
        baseline,
        allow_loader_change=args.allow_loader_change,
        allow_loader_closure_change=args.allow_loader_closure_change,
        allow_abi_change=args.allow_abi_change,
    )

    if args.core_elf is not None:
        pairs: list[tuple[Path, Path]] = []
        for raw_pair in args.port_pair:
            if "::" in raw_pair:
                bp, ep = raw_pair.split("::", 1)
            elif raw_pair.count(":") == 1:
                bp, ep = raw_pair.split(":", 1)
            else:
                print(f"ERROR: --port-pair requires PORT_BIN::PORT_ELF or PORT_BIN:PORT_ELF (got {raw_pair!r})", file=sys.stderr)
                return 2
            pairs.append((Path(bp), Path(ep)))
        violations.extend(check_binary_ratchets(args.core_elf, pairs))

    report = {
        "status": "PASS" if (not violations and (not args.ratchet_check or not ratchet_hints)) else "FAIL",
        "files_scanned": metrics["file_count"],
        "cycles": len(metrics["cycles"]),
        "sdk_headers": metrics["sdk_header_count"],
        "sdk_leaks": len(metrics["sdk_leaks"]),
        "layer2_pure_files": len(metrics["layer2_pure_files"]),
        "frozen_loader_closure_headers": len(metrics["frozen_loader_closure_headers"]),
        "core_abi_lock": metrics["core_abi_lock"],
        "port_overlaps": metrics["port_overlaps"],
        "violation_count": len(violations),
        "violations": violations,
        "ratchet_hints": ratchet_hints,
    }

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")

    if violations:
        print(f"ARCHITECTURE BOUNDARY FAIL: {len(violations)} violation(s)")
        for v in violations:
            print(f"  [{v['rule']}] {v['target']}: {v['message']}")
        return 1

    if args.ratchet_check and ratchet_hints:
        print(f"ARCHITECTURE RATCHET CHECK: {len(ratchet_hints)} ceiling(s) can be tightened:")
        for hint in ratchet_hints:
            print(f"  {hint}")
        return 1

    print(
        f"ARCHITECTURE BOUNDARY PASS: files={metrics['file_count']} cycles=0 "
        f"sdk_leaks=0 loader_closure={len(metrics['frozen_loader_closure_headers'])} "
        f"abi_words={metrics['core_abi_lock']['descriptor_word_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
