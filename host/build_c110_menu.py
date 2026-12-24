"""Thin CLI compatibility wrapper forwarding Nikon ZR builds to ``build_port_core.py``."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from build_port_core import (
    BASE,
    CODE,
    ROOT,
    SOURCE_SHA,
    build_c110_menu,
    write_zr_gen_addrs,
)
from profile_registry import default_target, zr_addr_maps, zr_target_hooks

ZR_TARGET_HOOKS = zr_target_hooks(ROOT)
ZR_ADDR_MAPS = zr_addr_maps(ROOT)
_DEFAULT_ZR = default_target(ROOT)
HOOKS, PTP_PREIMAGES = ZR_TARGET_HOOKS[_DEFAULT_ZR]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware', type=Path, required=True, help='pinned original ZR application component')
    parser.add_argument('--target', choices=tuple(ZR_TARGET_HOOKS), default=None, help='explicit ZR target (auto-detected by SHA-256 if omitted)')
    parser.add_argument('--output-dir', default='build/native-menu-build', help='isolated build directory (in-tree or out-of-tree)')
    parser.add_argument('--overwrite', action='store_true', help='replace an existing --output-dir')
    parser.add_argument('--timeout', type=int, default=60, help='per-invocation compiler/linker timeout in seconds (default: 60)')
    parser.add_argument('--demo-frames', type=int, default=450, help='bounded test duration; full demo acceptance requires 450')
    parser.add_argument('--native-capture', action='store_true', help='link native C1.10 capture bindings; release still requires exact-image evidence')
    parser.add_argument('--sensor-trace', action='store_true', help='link bounded passive native sensor submit/return tracing; no active sensor commands')
    parser.add_argument('--event-trace', action='store_true', help='fixed consumed-input/native event templates; implies --sensor-trace')
    parser.add_argument('--card-port-inputs', action='store_true', help='compile native inputs for a card Port')
    parser.set_defaults(qemu_test=False, capture_experiment=False, native_file_test_backend=False, fault_case=None, fault_module_dir='', fault_on_shooting=False)
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error('--timeout must be a positive integer')
    if not 1 <= args.demo_frames <= 450:
        parser.error('demo frames must be 1..450')
    manifest = build_c110_menu(
        args.firmware, args.output_dir, target=args.target, allowed_targets=tuple(ZR_TARGET_HOOKS),
        overwrite=args.overwrite, timeout=args.timeout, demo_frames=args.demo_frames,
        native_capture=args.native_capture, sensor_trace=args.sensor_trace, event_trace=args.event_trace,
        card_port_inputs=args.card_port_inputs, qemu_test=args.qemu_test,
        capture_experiment=args.capture_experiment, native_file_test_backend=args.native_file_test_backend,
        fault_case=args.fault_case, fault_module_dir=args.fault_module_dir,
        fault_on_shooting=args.fault_on_shooting,
    )
    if not args.card_port_inputs and manifest is not None:
        print(json.dumps({k: manifest[k] for k in ('sha256', 'code_bytes', 'flashable', 'qualification')}, indent=2))


if __name__ == '__main__':
    main()
