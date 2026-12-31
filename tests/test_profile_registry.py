"""Unit tests for Track A9 declarative target registry, unified builder, and linux/overlay_recipe.c."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))
sys.path.insert(0, str(ROOT / 'emulation'))

from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path


class ProfileRegistryTests(unittest.TestCase):
    def test_declarative_discovery_and_nikon_zr_compat(self) -> None:
        import profile_registry as reg
        import target_c110

        targets = reg.list_targets(ROOT)
        self.assertEqual(targets, ('zr-c110', 'zr-c200', 'z9-c532', 'z9-c533', 'z63-c201'))
        self.assertEqual(reg.default_target(ROOT), 'zr-c110')
        # Legacy policy file targets/nikon-zr.json remains intact and ignored by v1 registry.
        legacy = target_c110.load_profile(ROOT)
        self.assertEqual(legacy['model'], 'Nikon ZR')
        self.assertNotIn('nikon-zr', targets)

        # Dropping a new targets/<target>.json into an isolated root is discovered with 0 Python edits.
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='fx-reg-add-') as td:
            fake_root = Path(td)
            tdir = fake_root / 'targets'
            tdir.mkdir()
            for p in (ROOT / 'targets').glob('*.json'):
                (tdir / p.name).write_bytes(p.read_bytes())
            doc = json.loads((ROOT / 'targets/z9-c532.json').read_text(encoding='utf-8'))
            doc['target'] = 'z8-c200'
            doc['order'] = 60
            doc['default'] = False
            doc['model'] = 'Nikon Z8'
            doc['version'] = 'C 2.00'
            doc['sha256'] = 'aa' * 32
            doc['module_identity'] = 'bb' * 32
            (tdir / 'z8-c200.json').write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
            self.assertEqual(reg.list_targets(fake_root), (*targets, 'z8-c200'))
            profs = reg.platform_profiles(fake_root)
            self.assertIn('z8-c200', profs)
            self.assertEqual(profs['z8-c200']['model'], 'Nikon Z8')

            # Negative controls: mismatched stem, bad SHA-256, missing key, bool integer.
            bad = dict(doc, target='wrong-name')
            (tdir / 'z8-c200.json').write_text(json.dumps(bad) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                reg.load_raw_profiles(fake_root)
            bad = dict(doc, sha256='not-a-sha')
            (tdir / 'z8-c200.json').write_text(json.dumps(bad) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                reg.load_raw_profiles(fake_root)
            bad = dict(doc)
            del bad['functions']
            (tdir / 'z8-c200.json').write_text(json.dumps(bad) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                reg.load_raw_profiles(fake_root)
        with self.assertRaises(ValueError):
            reg.parse_int(True)

    def test_r_arch_08_zero_duplicate_target_dicts(self) -> None:
        import displaced
        import inspect_card_format as icf
        import inspect_nor_access as ina
        import inspect_nor_cpu as inc
        import inspect_nor_resource as inr
        import inspect_nvm_guard as ing
        import native_font_sites as nfs
        import native_ui_dispatch_sites as uid
        import platform_profiles as pp
        import profile_registry as reg
        import verify_architecture_boundaries as vab

        metrics = vab.analyze_repo(ROOT)
        self.assertEqual(metrics['target_dict_files'], ['host/verify_architecture_boundaries.py'])

        expected = list(reg.list_targets(ROOT))
        for label, mapping in (
            ('platform_profiles.PROFILES', pp.PROFILES),
            ('platform_profiles.UI_CONDITION_ABI', pp.UI_CONDITION_ABI),
            ('displaced.SITES', displaced.SITES),
            ('inspect_card_format.SPECS', icf.SPECS),
            ('inspect_nvm_guard.SPECS', ing.SPECS),
            ('inspect_nor_access.PROFILES', ina.PROFILES),
            ('inspect_nor_cpu.PROFILES', inc.PROFILES),
            ('inspect_nor_resource.PROFILES', inr.PROFILES),
            ('native_font_sites.PROFILES', nfs.PROFILES),
            ('native_ui_dispatch_sites.PROFILES', uid.PROFILES),
        ):
            self.assertEqual(list(mapping.keys()), expected, label)

        descs = pp.validate_target_descriptors()
        for target, desc in descs.items():
            self.assertEqual(desc['builder'], 'build_port_core.py', target)

    def test_thin_cli_wrappers_and_api_parity(self) -> None:
        import build_c110_menu as bcm
        import build_port_core as bpc
        import build_z63_core as bz63
        import build_z9_core as bz9

        self.assertEqual(tuple(bcm.ZR_TARGET_HOOKS), ('zr-c110', 'zr-c200'))
        self.assertEqual(tuple(bcm.ZR_ADDR_MAPS), ('zr-c110', 'zr-c200'))
        self.assertEqual(bcm.HOOKS, bcm.ZR_TARGET_HOOKS['zr-c110'][0])
        self.assertEqual(bz9.HOOKS, bpc.standard_core_hooks('z9-c532'))
        self.assertEqual(bz63.HOOKS, bpc.standard_core_hooks('z63-c201'))

        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='fx-zr-addrs-') as td:
            out = Path(td)
            for tgt in ('zr-c110', 'zr-c200'):
                sub = out / tgt
                sub.mkdir()
                bcm.write_zr_gen_addrs(sub, tgt)
                hdr = (sub / 'zr_gen_addrs.h').read_text(encoding='ascii')
                self.assertIn('#define FX_ZR_USB_VER_STR', hdr)
                self.assertIn('#define FX_ZR_HEAP_ALLOC', hdr)

        for script in ('build_port_core.py', 'build_c110_menu.py', 'build_z9_core.py', 'build_z63_core.py'):
            r_help = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'host' / script), '--help'],
                cwd=ROOT, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_help.returncode, 0, script + ': ' + r_help.stderr)
            r_bad = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'host' / script),
                 '--firmware', 'missing.bin', '--output-dir', 'out', '--timeout', '0'],
                cwd=ROOT, capture_output=True, text=True, timeout=30,
            )
            self.assertNotEqual(r_bad.returncode, 0, script)

    def test_verify_dist_target_matching_and_export_sdk_profiles(self) -> None:
        import export_sdk
        import platform_profiles as pp
        import verify_dist

        all_targets = list(pp.PROFILES.keys())
        for target, prof in pp.PROFILES.items():
            zp = prof['zplugin']
            self.assertEqual(verify_dist._match_target(zp['name'], all_targets), target)
            self.assertEqual(verify_dist._match_target(zp['loader_name'], all_targets), target)

        custom_profiles = {
            'z8-c200': {'zplugin': {'name': 'custom-z8-embedded.zplugin', 'loader_name': 'custom-z8-boot.zplugin'}},
        }
        self.assertEqual(
            verify_dist._match_target('custom-z8-boot.zplugin', ['z8-c200'], profiles=custom_profiles),
            'z8-c200',
        )
        self.assertIsNone(verify_dist._match_target('unrelated.zplugin', ['z8-c200'], profiles=custom_profiles))

        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='fx-sdk-reg-') as td:
            sdk_out = Path(td) / 'sdk'
            export_sdk.export(sdk_out)
            self.assertTrue((sdk_out / 'host/profile_registry.py').is_file())
            self.assertTrue((sdk_out / 'targets/nikon-zr.json').is_file())
            for target in all_targets:
                self.assertTrue((sdk_out / f'targets/{target}.json').is_file(), target)

    def test_linux_overlay_recipe_pure_unit_asan(self) -> None:
        import verify_architecture_boundaries as vab

        metrics = vab.analyze_repo(ROOT)
        for rel in ('linux/fenestra_file_overlay.c', 'linux/overlay_recipe.c'):
            m = metrics['complexity_metrics'][rel]
            self.assertLessEqual(m['sloc'], 500, (rel, m))
            self.assertLessEqual(m['max_fn_lines'], 100, (rel, m))
            self.assertLessEqual(m['max_fn_cc'], 40, (rel, m))

        ensure_gcc_ready(self)
        harness = r'''
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "overlay_recipe.h"

int main(void) {
    /* 1. Digest parser: valid lower/upper hex + negative controls */
    uint8_t digest[32];
    const char *hex_lo = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    const char *hex_hi = "FEDCBA9876543210FEDCBA9876543210FEDCBA9876543210FEDCBA9876543210";
    assert(fx_overlay_parse_digest(hex_lo, digest) == 0);
    assert(digest[0] == 0x01u && digest[7] == 0xefu && digest[31] == 0xefu);
    assert(fx_overlay_parse_digest(hex_hi, digest) == 0);
    assert(digest[0] == 0xfeu && digest[7] == 0x10u);
    assert(fx_overlay_parse_digest(NULL, digest) == -1);
    assert(fx_overlay_parse_digest("0123", digest) == -1);
    assert(fx_overlay_parse_digest("zz23456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", digest) == -1);

    /* 2. MAX_BYTES parser: 64-bit positive values + rejections */
    uint64_t limit = 0u;
    assert(fx_overlay_parse_max_bytes("5368709120", &limit) == 0 && limit == UINT64_C(5368709120));
    assert(fx_overlay_parse_max_bytes("0", &limit) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("-10", &limit) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("128x", &limit) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("", &limit) == -1 && errno == EINVAL);
    assert(fx_overlay_parse_max_bytes("999999999999999999999999999", &limit) == -1 && errno == EINVAL);

    /* 3. Mountinfo octal unescaping + line matching (spaces, long >512B heap path, invalid escapes) */
    char out[64];
    assert(fx_overlay_unescape_mountinfo("/a/b\\040c\\011d\\134e", 19u, out, sizeof(out)) == 0);
    assert(strcmp(out, "/a/b c\td\\e") == 0);
    assert(fx_overlay_unescape_mountinfo("/a\\000b", 7u, out, sizeof(out)) == -1 && errno == EILSEQ);
    assert(fx_overlay_unescape_mountinfo("/a\\04", 5u, out, sizeof(out)) == -1 && errno == EILSEQ);
    assert(fx_overlay_unescape_mountinfo("/a\\400", 6u, out, sizeof(out)) == -1 && errno == EILSEQ);
    assert(fx_overlay_unescape_mountinfo("/a\\089", 6u, out, sizeof(out)) == -1 && errno == EILSEQ);
    assert(fx_overlay_unescape_mountinfo("/abcdef", 7u, out, 4u) == -1 && errno == ENAMETOOLONG);

    const char *mi_space = "42 1 0:5 /root /mnt/build\\040with\\040space.prop ro - ramfs ramfs rw\n";
    assert(fx_overlay_mountinfo_line_matches(mi_space, "/mnt/build with space.prop") == 1);
    assert(fx_overlay_mountinfo_line_matches(mi_space, "/mnt/other.prop") == 0);
    assert(fx_overlay_mountinfo_line_matches("42 1 0:5", "/x") == -1 && errno == EIO);
    assert(fx_overlay_mountinfo_line_matches("42 1 0:5 /r /bad\\000p ro - x x rw\n", "/bad") == -1 && errno == EILSEQ);

    /* Heap-allocated >512 byte mountpoint path */
    char long_target[700];
    long_target[0] = '/';
    memset(long_target + 1, 'a', 600u);
    long_target[601] = '\0';
    char long_line[800];
    snprintf(long_line, sizeof(long_line), "99 1 0:5 / %s ro - ramfs ramfs rw\n", long_target);
    assert(fx_overlay_mountinfo_line_matches(long_line, long_target) == 1);

    /* 4. Verified copy + recipe reader negative controls */
    char s_tmpl[] = "/tmp/fx-ovrec-src-XXXXXX";
    char d_tmpl[] = "/tmp/fx-ovrec-dst-XXXXXX";
    int sfd = mkstemp(s_tmpl);
    int dfd = mkstemp(d_tmpl);
    assert(sfd >= 0 && dfd >= 0);
    unlink(s_tmpl);
    unlink(d_tmpl);
    const uint8_t payload[] = "fenestra-pure-overlay-recipe-test";
    uint8_t want_sha[32], wrong_sha[32];
    fx_sha256(payload, sizeof(payload) - 1u, want_sha);
    memcpy(wrong_sha, want_sha, 32u);
    wrong_sha[0] ^= 0xffu;
    assert(write(sfd, payload, sizeof(payload) - 1u) == (ssize_t)(sizeof(payload) - 1u));

    assert(lseek(sfd, 0, SEEK_SET) == 0);
    assert(fx_overlay_copy_verified_fd(sfd, dfd, want_sha, 1024u) == 0);
    assert(lseek(sfd, 0, SEEK_SET) == 0);
    assert(fx_overlay_copy_verified_fd(sfd, dfd, wrong_sha, 1024u) == -1 && errno == EBADMSG);
    assert(lseek(sfd, 0, SEEK_SET) == 0);
    assert(fx_overlay_copy_verified_fd(sfd, dfd, want_sha, 4u) == -1 && errno == EFBIG);

    uint8_t buf[64];
    assert(lseek(sfd, 0, SEEK_SET) == 0);
    assert(fx_overlay_read_recipe_fd(sfd, buf, sizeof(payload) - 1u, want_sha) == 0);
    assert(lseek(sfd, 0, SEEK_SET) == 0);
    assert(fx_overlay_read_recipe_fd(sfd, buf, sizeof(payload) - 2u, want_sha) == -1 && errno == EBADMSG);
    assert(lseek(sfd, 0, SEEK_SET) == 0);
    assert(fx_overlay_read_recipe_fd(sfd, buf, sizeof(payload), want_sha) == -1 && errno == EBADMSG);
    close(sfd);
    close(dfd);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='fx-ovrec-') as td:
            folder = Path(td)
            src = folder / 'test_overlay_recipe.c'
            exe = folder / 'test_overlay_recipe'
            src.write_text(harness, encoding='ascii')
            rc = run_cmd([
                'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-fsanitize=address,undefined',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'linux'),
                to_runner_path(src),
                to_runner_path(ROOT / 'linux/overlay_recipe.c'),
                to_runner_path(ROOT / 'src/overlay_ranges.c'),
                to_runner_path(ROOT / 'src/sha256.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(rc.returncode, 0, rc.stdout + rc.stderr)
            rr = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(rr.returncode, 0, rr.stdout + rr.stderr)


if __name__ == '__main__':
    unittest.main()
