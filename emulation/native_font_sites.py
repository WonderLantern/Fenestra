"""Paired original font-request mutex calls, independently located per target.

Request IDs 0x420d0032..0x420d003a all carry a font configuration in x0.
The global engine-init request (0x31) and other graphics requests are excluded.
"""
import hashlib
from native_ui_dispatch_sites import call

BASE = 0x40160000
PROFILES = {
    'zr-c110': dict(
        sha256='606d6116dc8e1560fb1608743a18840e0f7ab2617d11bcf02af025405aca1542',
        prefix='fx_c110_font_', lock=0x402f08f8, unlock=0x402f090c,
        line_probe=0x402f9f00,measure=0x408e2050,set_layout=0x408e17dc,
        enter=[0x402f91f0, 0x402f953c, 0x402f9654, 0x402fa504, 0x402fa64c,
               0x402fa7a8, 0x402fa960, 0x402fabac, 0x402fac68]),
    'zr-c200': dict(
        sha256='3816aedfb282d43a789621a7ace741ef3c2696ea318c35a29f2fdac214682978',
        prefix='fx_c110_font_', lock=0x402f09e8, unlock=0x402f09fc,
        line_probe=0x402f9ff0,measure=0x408e3ed0,set_layout=0x408e365c,
        enter=[0x402f92e0, 0x402f962c, 0x402f9744, 0x402fa5f4, 0x402fa73c,
               0x402fa898, 0x402faa50, 0x402fac9c, 0x402fad58]),
    'z9-c532': dict(
        sha256='6380ded18395ce11cb327c766721274c85127d2cf1a1e887ee60e3d156810bdd',
        prefix='fx_z9_font_', lock=0x402e4364, unlock=0x402e4378,
        line_probe=0x402ed94c,measure=0x4088f2a0,set_layout=0x4088ea2c,
        enter=[0x402ecc3c, 0x402ecf88, 0x402ed0a0, 0x402edf50, 0x402ee098,
               0x402ee1f4, 0x402ee3ac, 0x402ee5f8, 0x402ee6b4]),
    'z9-c533': dict(
        sha256='21ee53fe528b05099719723396134c8adf76a4491c33de61cc89c0ce4a872010',
        prefix='fx_z9_font_', lock=0x402e4364, unlock=0x402e4378,
        line_probe=0x402ed94c,measure=0x4088f2a0,set_layout=0x4088ea2c,
        enter=[0x402ecc3c, 0x402ecf88, 0x402ed0a0, 0x402edf50, 0x402ee098,
               0x402ee1f4, 0x402ee3ac, 0x402ee5f8, 0x402ee6b4]),
    'z63-c201': dict(
        sha256='d78e4d0358f550d9f3a3a9da3a8beee314a3b90de8bcc13117e029f7821cf252',
        prefix='fx_z63_font_', lock=0x402ee264, unlock=0x402ee278,
        line_probe=0x402f7648,measure=0x408dbcc8,set_layout=0x408db454,
        enter=[0x402f6970, 0x402f6cd0, 0x402f6de8, 0x402f7c10, 0x402f7d54,
               0x402f7eac, 0x402f805c, 0x402f8278, 0x402f8330]),
}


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
