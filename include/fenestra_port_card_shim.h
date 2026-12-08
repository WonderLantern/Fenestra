#ifndef FENESTRA_PORT_CARD_SHIM_H
#define FENESTRA_PORT_CARD_SHIM_H

#include <stddef.h>
#include <stdint.h>
#ifndef FX_PORT_SHIM_TEST
#include <stdatomic.h>
#endif

/* Port-layer card I/O shim:
 * 1. Rewrites "A:..." paths to the active boot drive stored by card-loader at
 *    FX_BOOT_CONTROL_ADDRESS + 16 (0x401ff010; defaults to 'A' when 0).
 * 2. Translates FAT32 8.3 short names (<stem>.OFF <-> <stem>.wlm.disabled) and
 *    lowercases uppercase SFN entries so frozen Core code sees the same
 *    logical module names on both exFAT and FAT32 cards without modifying Core.
 */

#ifdef FX_PORT_SHIM_TEST
extern char fx_port_shim_test_active_drive(void);
extern int32_t fx_port_shim_test_open(const char *, uint32_t, uint32_t);
extern uint32_t fx_port_shim_test_unlink(const char *);
extern uint32_t fx_port_shim_test_dir_open(const char *, int32_t *);
extern uint32_t fx_port_shim_test_dir_next(int32_t, void *);
extern uint32_t fx_port_shim_test_rename(const char *, const char *);
#define FX_PORT_SHIM_RAW_OPEN(p, f, a) fx_port_shim_test_open((p), (f), (a))
#define FX_PORT_SHIM_RAW_UNLINK(p) fx_port_shim_test_unlink((p))
#define FX_PORT_SHIM_RAW_DIR_OPEN(p, fd) fx_port_shim_test_dir_open((p), (fd))
#define FX_PORT_SHIM_RAW_DIR_NEXT(fd, buf) fx_port_shim_test_dir_next((fd), (buf))
#define FX_PORT_SHIM_RAW_RENAME(a, b) fx_port_shim_test_rename((a), (b))
#elif defined(FX_PORT_CARD_OPEN)
#define FX_PORT_SHIM_RAW_OPEN(p, f, a) \
    ((int32_t (*)(const char *, uint32_t, uint32_t))(uintptr_t)(FX_PORT_CARD_OPEN))((p), (f), (a))
#define FX_PORT_SHIM_RAW_UNLINK(p) \
    ((uint32_t (*)(const char *))(uintptr_t)(FX_PORT_CARD_UNLINK))((p))
#define FX_PORT_SHIM_RAW_DIR_OPEN(p, fd) \
    ((uint32_t (*)(const char *, int32_t *))(uintptr_t)(FX_PORT_CARD_DIR_OPEN))((p), (fd))
#define FX_PORT_SHIM_RAW_DIR_NEXT(fd, buf) \
    ((uint32_t (*)(int32_t, void *))(uintptr_t)(FX_PORT_CARD_DIR_NEXT))((fd), (buf))
#define FX_PORT_SHIM_RAW_RENAME(a, b) \
    ((uint32_t (*)(const char *, const char *))(uintptr_t)(FX_PORT_CARD_RENAME))((a), (b))
#endif

static inline char fx_port_active_drive(void) {
#ifdef FX_PORT_SHIM_TEST
    char d = fx_port_shim_test_active_drive();
    return (d == 'B') ? 'B' : 'A';
#else
    uint32_t v = atomic_load_explicit(
        (const _Atomic uint32_t *)(uintptr_t)UINT64_C(0x401ff010),
        memory_order_acquire);
    return ((v & UINT32_C(0xffffff00)) == UINT32_C(0x46584400) &&
            (v & 0xffu) == (uint32_t)'B') ? 'B' : 'A';
#endif
}

static inline char fx_port_ascii_lower(char c) {
    return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
}

static inline int fx_port_is_fenestra_path(const char *path) {
    static const char dir[] = "fenestra";
    if (!path || (path[0] != 'A' && path[0] != 'a') || path[1] != ':') return 0;
    if (path[2] != '\\' && path[2] != '/') return 0;
    for (size_t i = 0u; i < 8u; ++i) {
        if (fx_port_ascii_lower(path[3u + i]) != dir[i]) return 0;
    }
    char next = path[11u];
    return next == '\0' || next == '\\' || next == '/';
}

static inline const char *fx_port_rewrite_drive(const char *path, char *buf, size_t cap) {
    if (!path || !buf || cap < 3u) return path;
    char drv = fx_port_active_drive();
    if (drv == 'A' || !fx_port_is_fenestra_path(path)) return path;
    size_t i = 0u;
    for (; path[i]; ++i) {
        if (i + 1u >= cap) return path;
        buf[i] = path[i];
    }
    buf[i] = '\0';
    buf[0] = drv;
    return buf;
}

static inline int fx_port_disabled_to_off(const char *path, char *out, size_t cap) {
    static const char suffix[] = ".wlm.disabled";
    if (!path || !out) return 0;
    size_t len = 0u;
    while (path[len]) {
        if (len >= 255u) return 0;
        ++len;
    }
    if (len <= 13u) return 0;
    size_t stem_end = len - 13u;
    char prev = path[stem_end - 1u];
    if (prev == '\\' || prev == '/' || prev == ':') return 0;
    for (size_t i = 0u; i < 13u; ++i) {
        if (fx_port_ascii_lower(path[stem_end + i]) != suffix[i]) return 0;
    }
    if (stem_end + 5u > cap) return 0;
    for (size_t i = 0u; i < stem_end; ++i) out[i] = path[i];
    out[stem_end + 0u] = '.';
    out[stem_end + 1u] = 'o';
    out[stem_end + 2u] = 'f';
    out[stem_end + 3u] = 'f';
    out[stem_end + 4u] = '\0';
    return 1;
}

#if defined(FX_PORT_SHIM_TEST) || defined(FX_PORT_CARD_OPEN)
static inline int32_t fx_port_card_open(const char *path, uint32_t flags, uint32_t attr) {
    char pbuf[256];
    const char *p = fx_port_rewrite_drive(path, pbuf, sizeof(pbuf));
    int32_t fd = FX_PORT_SHIM_RAW_OPEN(p, flags, attr);
    if (fd < 0 && flags == 0u) {
        uint32_t err = (uint32_t)fd;
        if (err == UINT32_C(0x80001001) || err == UINT32_C(0x80000010)) {
            char alt[256];
            if (fx_port_disabled_to_off(p, alt, sizeof(alt))) {
                int32_t fd2 = FX_PORT_SHIM_RAW_OPEN(alt, flags, attr);
                if (fd2 >= 0 || err == UINT32_C(0x80001001)) return fd2;
            }
        }
    }
    return fd;
}

static inline uint32_t fx_port_card_unlink(const char *path) {
    char pbuf[256];
    const char *p = fx_port_rewrite_drive(path, pbuf, sizeof(pbuf));
    return FX_PORT_SHIM_RAW_UNLINK(p);
}

static inline uint32_t fx_port_card_dir_open(const char *path, int32_t *fd) {
    char pbuf[256];
    const char *p = fx_port_rewrite_drive(path, pbuf, sizeof(pbuf));
    return FX_PORT_SHIM_RAW_DIR_OPEN(p, fd);
}

static inline uint32_t fx_port_card_dir_next(int32_t fd, void *entry) {
    uint32_t r = FX_PORT_SHIM_RAW_DIR_NEXT(fd, entry);
    if (r != 0u || !entry) return r;
    uint8_t *d = (uint8_t *)entry;
    static const char suffix[] = ".wlm.disabled";
    if (d[14] == 0u && d[15] == 0u) {
        size_t n = 0u;
        for (; n < 13u && d[n]; ++n) {
            if (d[n] >= 'A' && d[n] <= 'Z') d[n] = (uint8_t)(d[n] + 32u);
        }
        if (n >= 5u && n <= 12u &&
            d[n - 4u] == '.' && d[n - 3u] == 'o' && d[n - 2u] == 'f' && d[n - 1u] == 'f') {
            size_t stem = n - 4u;
            size_t pos = 0u;
            for (size_t i = 0u; i < stem; ++i, ++pos) {
                d[14u + pos * 2u] = d[i];
                d[15u + pos * 2u] = 0u;
            }
            for (size_t i = 0u; i < 13u; ++i, ++pos) {
                d[14u + pos * 2u] = (uint8_t)suffix[i];
                d[15u + pos * 2u] = 0u;
            }
            d[14u + pos * 2u] = 0u;
            d[15u + pos * 2u] = 0u;
        }
    } else {
        /* Also translate UTF-16LE LFN "<stem>.off" -> "<stem>.wlm.disabled" (stem <= 15). */
        size_t n = 0u;
        int ascii = 1;
        while (n < 24u) {
            uint16_t ch = (uint16_t)((uint16_t)d[14u + n * 2u] | ((uint16_t)d[15u + n * 2u] << 8u));
            if (!ch) break;
            if (ch > 127u) { ascii = 0; break; }
            ++n;
        }
        if (ascii && n >= 5u && n <= 19u &&
            d[14u + n * 2u] == 0u && d[15u + n * 2u] == 0u &&
            fx_port_ascii_lower((char)d[14u + (n - 4u) * 2u]) == '.' &&
            fx_port_ascii_lower((char)d[14u + (n - 3u) * 2u]) == 'o' &&
            fx_port_ascii_lower((char)d[14u + (n - 2u) * 2u]) == 'f' &&
            fx_port_ascii_lower((char)d[14u + (n - 1u) * 2u]) == 'f') {
            size_t stem = n - 4u;
            for (size_t i = 0u; i < stem; ++i)
                d[14u + i * 2u] = (uint8_t)fx_port_ascii_lower((char)d[14u + i * 2u]);
            for (size_t i = 0u; i < 13u; ++i) {
                d[14u + (stem + i) * 2u] = (uint8_t)suffix[i];
                d[15u + (stem + i) * 2u] = 0u;
            }
            d[14u + (stem + 13u) * 2u] = 0u;
            d[15u + (stem + 13u) * 2u] = 0u;
        }
    }
    return r;
}

static inline uint32_t fx_port_card_rename(const char *from, const char *to) {
    char fbuf[256], tbuf[256];
    const char *f = fx_port_rewrite_drive(from, fbuf, sizeof(fbuf));
    const char *t = fx_port_rewrite_drive(to, tbuf, sizeof(tbuf));
    uint32_t r = FX_PORT_SHIM_RAW_RENAME(f, t);
    if (r == 0u) return 0u;
    char falt[256], talt[256];
    int f_off = fx_port_disabled_to_off(f, falt, sizeof(falt));
    int t_off = fx_port_disabled_to_off(t, talt, sizeof(talt));
    if ((f_off || t_off) &&
        (r == UINT32_C(0x80001001) || (r == UINT32_C(0x80000010) && f_off))) {
        return FX_PORT_SHIM_RAW_RENAME(f_off ? falt : f, t_off ? talt : t);
    }
    return r;
}
#endif

#endif
