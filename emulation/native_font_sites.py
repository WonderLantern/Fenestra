"""Paired original font-request mutex calls, independently located per target.

Request IDs 0x420d0032..0x420d003a all carry a font configuration in x0.
The global engine-init request (0x31) and other graphics requests are excluded.
"""
import hashlib
from pathlib import Path
import sys
_HOST_DIR = str(Path(__file__).resolve().parents[1] / 'host')
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)
from native_ui_dispatch_sites import call
from profile_registry import font_site_profiles

BASE = 0x40160000
PROFILES = font_site_profiles()


def sites(target, version=2):
    p = PROFILES[target]
    result={at + delta: p['prefix'] + name for at in p['enter']
            for delta, name in ((0, 'enter'), (28, 'leave'))}
    if version>=2:result[p['line_probe']]=p['prefix']+'line_metrics'
    return result


def verify_original(target, data):
    p = PROFILES[target]
    if hashlib.sha256(data).hexdigest() != p['sha256']:
        raise ValueError('native font original identity differs')
    for at in p['enter']:
        if data[at - BASE:at - BASE + 4] != call(at, p['lock']):
            raise ValueError('native font request lock differs')
        leave = at + 28
        if data[leave - BASE:leave - BASE + 4] != call(leave, p['unlock']):
            raise ValueError('native font request unlock differs')
        # The request waits for event bit 2 before releasing the same mutex.
        ev2 = (bytes.fromhex('e0031f32'), bytes.fromhex('40008052'))
        if data[at - BASE + 4:at - BASE + 8] not in ev2 or \
                data[at - BASE + 20:at - BASE + 24] not in ev2:
            raise ValueError('native font request completion event differs')
    at=p['line_probe']
    if data[at-BASE:at-BASE+4]!=call(at,p['measure']) or data[at-BASE-16:at-BASE-12]!=call(at-16,p['set_layout']):
        raise ValueError('native minimum-line-height probe differs')
    return dict(target=target, original_sha256=p['sha256'], paired_requests=9)
