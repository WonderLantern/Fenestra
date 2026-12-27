#ifndef FENESTRA_PORT_CARD_SHIM_H
#define FENESTRA_PORT_CARD_SHIM_H

#include <stddef.h>
#include <stdint.h>
#ifndef FX_PORT_SHIM_TEST
#include <stdatomic.h>
#endif

/* Port-layer module catalog card I/O shim (slot 0 'A:' exclusive):
 * Translates FAT32 8.3 short names (<stem>.OFF <-> <stem>.wlm.disabled) and
 * lowercases uppercase SFN entries strictly for Fenestra module paths under
 * A:\FENESTRA\ across open, rename, unlink, and directory enumeration.
 * Public camera.card.* bindings stay bound to raw unmodified firmware calls so
 * general filesystem APIs never rewrite ordinary .off files (FS-01/02/03).
 */

#ifdef FX_PORT_SHIM_TEST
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
#else
extern int32_t fx_port_raw_card_open(const char *, uint32_t, uint32_t);
extern uint32_t fx_port_raw_card_unlink(const char *);
extern uint32_t fx_port_raw_card_dir_open(const char *, int32_t *);
extern uint32_t fx_port_raw_card_dir_next(int32_t, void *);
extern uint32_t fx_port_raw_card_rename(const char *, const char *);
#define FX_PORT_SHIM_RAW_OPEN(p, f, a) fx_port_raw_card_open((p), (f), (a))
#define FX_PORT_SHIM_RAW_UNLINK(p) fx_port_raw_card_unlink((p))
#define FX_PORT_SHIM_RAW_DIR_OPEN(p, fd) fx_port_raw_card_dir_open((p), (fd))
#define FX_PORT_SHIM_RAW_DIR_NEXT(fd, buf) fx_port_raw_card_dir_next((fd), (buf))
#define FX_PORT_SHIM_RAW_RENAME(a, b) fx_port_raw_card_rename((a), (b))
#endif

#ifndef FX_PORT_BOOT_DRIVE
#ifdef FX_TARGET_BOOT_DRIVE
#define FX_PORT_BOOT_DRIVE FX_TARGET_BOOT_DRIVE
#elif defined(FX_BOOT_DRIVE)
#define FX_PORT_BOOT_DRIVE FX_BOOT_DRIVE
#else
#define FX_PORT_BOOT_DRIVE 'A'
#endif
#endif

#ifdef FX_UNIVERSAL_CORE
char fx_core_boot_drive(void);
static inline char fx_port_active_drive(void) {
    /* Universal Core queries the live slot 0 boot drive passed by Loader (SL-08). */
    return fx_core_boot_drive();
}
#else
static inline char fx_port_active_drive(void) {
    /* Compatibility helper: Fenestra boots exclusively from physical slot 0. */
    return (char)FX_PORT_BOOT_DRIVE;
}
#endif

static inline char fx_port_ascii_lower(char c) {
    return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
}

static inline int fx_port_is_fenestra_path(const char *path) {
    static const char dir[] = "fenestra";
    char want = fx_port_ascii_lower(fx_port_active_drive());
    if (!path || fx_port_ascii_lower(path[0]) != want || path[1] != ':') return 0;
    if (path[2] != '\\' && path[2] != '/') return 0;
    for (size_t i = 0u; i < 8u; ++i) {
        if (fx_port_ascii_lower(path[3u + i]) != dir[i]) return 0;
    }
    char next = path[11u];
    return next == '\0' || next == '\\' || next == '/';
}

static inline int fx_port_disabled_to_off(const char *path, char *out, size_t cap) {
    static const char suffix[] = ".wlm.disabled";
    if (!path || !out || !fx_port_is_fenestra_path(path)) return 0;
    size_t len = 0u;
    while (path[len]) {
        if (len >= 255u) return 0;
        ++len;
    }
    if (len <= 13u) return 0;
    size_t stem_end = len - 13u;
    char prev = path[stem_end - 1u];
    if (prev == '\\' || prev == '/' || prev == ':') return 0;
    /* Only translate direct children of A:\FENESTRA\ (no subdirectories). */
    for (size_t i = 12u; i < stem_end; ++i) {
        if (path[i] == '\\' || path[i] == '/') return 0;
    }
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

static inline void fx_port_translate_module_dirent(void *entry) {
    if (!entry) return;
    uint8_t *d = (uint8_t *)entry;
    static const char suffix[] = ".wlm.disabled";
    if (d[14] == 0u && d[15] == 0u) {
        size_t n = 0u;
        int ascii = 1;
        for (; n < 12u && d[n]; ++n) {
            uint8_t c = d[n];
            if (c < 0x20u || c >= 0x7fu || c == '\\' || c == '/') {
                ascii = 0;
                break;
            }
        }
        if (ascii && n > 0u && d[n] == 0u) {
            for (size_t i = 0u; i < n; ++i) {
                d[i] = (uint8_t)fx_port_ascii_lower((char)d[i]);
            }
            if (n >= 5u &&
                d[n - 4u] == '.' && d[n - 3u] == 'o' &&
                d[n - 2u] == 'f' && d[n - 1u] == 'f') {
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
        }
    } else {
        /* Also translate UTF-16LE LFN "<stem>.off" -> "<stem>.wlm.disabled" (stem <= 31). */
        size_t n = 0u;
        int ascii = 1;
        while (n < 40u) {
            uint16_t ch = (uint16_t)((uint16_t)d[14u + n * 2u] | ((uint16_t)d[15u + n * 2u] << 8u));
            if (!ch) break;
            if (ch < 0x20u || ch >= 0x7fu || ch == '\\' || ch == '/') { ascii = 0; break; }
            ++n;
        }
        if (ascii && n >= 5u && n <= 35u &&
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
}

/* Decode a Nikon directory record (14-byte SFN + 256 UTF-16LE LFN units) into a
 * strictly bounded printable-ASCII lowercase module filename. Control chars,
 * non-ASCII OEM bytes, path separators, and overlong/unterminated SFNs yield "". */
static inline void fx_port_decode_module_dirent_name(const uint8_t data[0x220], char *out, size_t out_cap) {
    if (!data || !out || !out_cap) return;
    out[0] = '\0';
    size_t out_n = 0u;
    for (; out_n < 256u; ++out_n) {
        uint32_t ch = (uint32_t)data[14u + 2u * out_n] | ((uint32_t)data[15u + 2u * out_n] << 8u);
        if (!ch) break;
        if (out_n >= out_cap - 1u || ch < 0x20u || ch >= 0x7fu || ch == '\\' || ch == '/') {
            out[0] = '\0';
            return;
        }
        out[out_n] = (char)fx_port_ascii_lower((char)ch);
    }
    if (out_n) {
        out[out_n] = '\0';
        return;
    }
    if (data[0]) {
        size_t j = 0u;
        int sfn_ok = 1;
        for (; j < 12u && j < out_cap - 1u && data[j]; ++j) {
            uint8_t c = data[j];
            if (c < 0x20u || c >= 0x7fu || c == '\\' || c == '/') {
                sfn_ok = 0;
                break;
            }
            out[j] = (char)fx_port_ascii_lower((char)c);
        }
        if (!sfn_ok || !j || data[j]) out[0] = '\0';
        else out[j] = '\0';
    }
}

static inline int32_t fx_port_card_open(const char *path, uint32_t flags, uint32_t attr) {
    int32_t fd = FX_PORT_SHIM_RAW_OPEN(path, flags, attr);
    if (fd < 0 && flags == 0u) {
        uint32_t err = (uint32_t)fd;
        if (err == UINT32_C(0x80001001) || err == UINT32_C(0x80000010)) {
            char alt[256];
            if (fx_port_disabled_to_off(path, alt, sizeof(alt))) {
                int32_t fd2 = FX_PORT_SHIM_RAW_OPEN(alt, flags, attr);
                if (fd2 >= 0 || err == UINT32_C(0x80001001)) return fd2;
            }
        }
    }
    return fd;
}

static inline uint32_t fx_port_card_unlink(const char *path) {
    uint32_t r = FX_PORT_SHIM_RAW_UNLINK(path);
    if (r == UINT32_C(0x80001001) || r == UINT32_C(0x80000010)) {
        char alt[256];
        if (fx_port_disabled_to_off(path, alt, sizeof(alt))) {
            uint32_t r2 = FX_PORT_SHIM_RAW_UNLINK(alt);
            if (r2 == 0u || r == UINT32_C(0x80001001)) return r2;
        }
    }
    return r;
}

static inline uint32_t fx_port_card_dir_open(const char *path, int32_t *fd) {
    return FX_PORT_SHIM_RAW_DIR_OPEN(path, fd);
}

static inline uint32_t fx_port_card_dir_next(int32_t fd, void *entry) {
    uint32_t r = FX_PORT_SHIM_RAW_DIR_NEXT(fd, entry);
    if (r == 0u) fx_port_translate_module_dirent(entry);
    return r;
}

static inline uint32_t fx_port_card_rename(const char *from, const char *to) {
    uint32_t r = FX_PORT_SHIM_RAW_RENAME(from, to);
    if (r == 0u) return 0u;
    char falt[256], talt[256];
    int f_off = fx_port_disabled_to_off(from, falt, sizeof(falt));
    int t_off = fx_port_disabled_to_off(to, talt, sizeof(talt));
    if ((f_off || t_off) &&
        (r == UINT32_C(0x80001001) || (r == UINT32_C(0x80000010) && f_off))) {
        return FX_PORT_SHIM_RAW_RENAME(f_off ? falt : from, t_off ? talt : to);
    }
    return r;
}

#endif
