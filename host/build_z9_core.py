"""Thin CLI compatibility wrapper forwarding Nikon Z9 builds to ``build_port_core.py``."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from build_port_core import (
    BASE,
    CODE,
    LIMIT,
    ROOT,
    build_standard_core,
    detect_target,
    standard_core_hooks,
)
from profile_registry import targets_for_legacy_builder

_TARGETS = targets_for_legacy_builder(Path(__file__).name, ROOT)
HOOKS = standard_core_hooks(_TARGETS[0])


def _detect_target(firmware, explicit=None):
    return detect_target(firmware, explicit, allowed_targets=_TARGETS)


def build(firmware, output, *, target=None, card_port_inputs=False, overwrite=False, timeout=60):
    return build_standard_core(
        firmware, output, target=target, allowed_targets=_TARGETS,
        card_port_inputs=card_port_inputs, overwrite=overwrite, timeout=timeout,
    )


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--firmware', required=True)
    p.add_argument('--output-dir', required=True)
    p.add_argument('--card-port-inputs', action='store_true', help='compile native inputs for a card Port')
    p.add_argument('--target', choices=_TARGETS, default=None, help='optional explicit Z9 target (auto-detected by SHA-256)')
    p.add_argument('--overwrite', action='store_true', help='replace an existing --output-dir')
    p.add_argument('--timeout', type=int, default=60, help='per-invocation compiler/linker timeout in seconds (default: 60)')
    a = p.parse_args(argv)
    if a.timeout < 1:
        p.error('--timeout must be a positive integer')
    r = build(a.firmware, a.output_dir, target=a.target, card_port_inputs=a.card_port_inputs, overwrite=a.overwrite, timeout=a.timeout)
    if not a.card_port_inputs:
        print(json.dumps({k: r[k] for k in ('target', 'code_bytes', 'candidate_sha256', 'boot_prefix_unchanged', 'flashable')}))


if __name__ == '__main__':
    main()
