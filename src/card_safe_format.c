#include "fenestra_safe_format.h"
#include "fenestra_memory.h"

static char ascii_lower(char c) {
    return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
}

static char normalize_drive(char boot_drive) {
    if (boot_drive >= 'a' && boot_drive <= 'z') return (char)(boot_drive - 32);
    if (boot_drive >= 'A' && boot_drive <= 'Z') return boot_drive;
    return 'A';
}

static int ci_prefix_boundary(const char *path, const char *prefix) {
    if (!path || !prefix) return 0;
    size_t i = 0u;
    while (prefix[i]) {
        char a = path[i];
        char b = prefix[i];
        if (!a) return 0;
        if (a == '/') a = '\\';
        if (b == '/') b = '\\';
        if (ascii_lower(a) != ascii_lower(b)) return 0;
        ++i;
    }
    char next = path[i];
    return next == '\0' || next == '\\' || next == '/';
}

static int has_dotdot_segment(const char *path) {
    size_t i = 0u;
    while (path[i]) {
        if ((i == 0u || path[i - 1u] == '\\' || path[i - 1u] == '/') &&
            path[i] == '.' && path[i + 1u] == '.' &&
            (path[i + 2u] == '\0' || path[i + 2u] == '\\' || path[i + 2u] == '/'))
            return 1;
        ++i;
    }
    return 0;
}

int fx_safe_format_path_allowed_drive(const char *path, char boot_drive,
                                      const char *const *media_dirs, uint32_t count) {
    if (!path || !media_dirs || !count) return 0;
    char drv = normalize_drive(boot_drive);
    if (ascii_lower(path[0]) != ascii_lower(drv) || path[1] != ':' ||
        (path[2] != '\\' && path[2] != '/'))
        return 0;
    if (has_dotdot_segment(path)) return 0;
    char deny_fx[16] = "A:\\FENESTRA";
    char deny_sp[16] = "A:\\SAPPLED.BIN";
    deny_fx[0] = drv;
    deny_sp[0] = drv;
    /* Explicit defense-in-depth deny list for Fenestra and AnyZCam loader files. */
    if (ci_prefix_boundary(path, deny_fx) || ci_prefix_boundary(path, deny_sp))
        return 0;
    for (uint32_t i = 0u; i < count; ++i) {
        if (media_dirs[i] && ci_prefix_boundary(path, media_dirs[i]))
            return 1;
    }
    return 0;
}

int fx_safe_format_path_allowed(const char *path, const char *const *media_dirs, uint32_t count) {
    return fx_safe_format_path_allowed_drive(path, 'A', media_dirs, count);
}

static int is_slot0_drive(const char *drive, char boot_drive) {
    if (!drive) return 0;
    char drv = normalize_drive(boot_drive);
    if (ascii_lower(drive[0]) != ascii_lower(drv)) return 0;
    return drive[1] == '\0' ||
           (drive[1] == ':' && (drive[2] == '\0' || ((drive[2] == '\\' || drive[2] == '/') && drive[3] == '\0')));
}

static int extract_entry_name(const uint8_t raw[0x220], char out[FX_SAFE_FORMAT_NAME_MAX]) {
    /* 1. Prefer valid 8.3 SFN when present (deletes arbitrary FAT32 CJK/emoji/long names). */
    if (raw[0] != 0u) {
        size_t n = 0u;
        int sfn_ok = 1;
        while (n < 12u && raw[n]) {
            uint8_t c = raw[n];
            /* Keep SFN strictly ASCII so OEM codepage bytes (>=0x80) fall back
             * to the unambiguous Unicode UTF-16LE LFN at raw[14..524). */
            if (c < 0x20u || c >= 0x7fu || c == '\\' || c == '/') {
                sfn_ok = 0;
                break;
            }
            out[n++] = (char)c;
        }
        if (sfn_ok && n > 0u && raw[n] == 0u) {
            out[n] = '\0';
            return 1;
        }
    }
    /* 2. Decode UTF-16LE LFN (up to 255 code units at raw[14..524)).
     * On Nikon PrFILE2 (SL-03 disassembly), narrow unlink/rmdir zero-extend
     * bytes 0x80..0xFF as Latin-1 (U+0080..U+00FF); emit single-byte Latin-1
     * when all code units <= 0xFF so accented exFAT names match stock PrFILE2,
     * and valid UTF-8 when any code unit > 0xFF (for UTF-8 filesystems). */
    size_t u16_len = 0u;
    int all_latin1 = 1;
    while (u16_len < 255u) {
        uint16_t ch = (uint16_t)((uint16_t)raw[14u + u16_len * 2u] |
                                 ((uint16_t)raw[15u + u16_len * 2u] << 8u));
        if (!ch) break;
        if (ch < 0x20u || ch == 0x7fu || ch == '\\' || ch == '/') return 0;
        if (ch > 0xffu) all_latin1 = 0;
        ++u16_len;
    }
    if (!u16_len) return 0;
    uint16_t tail = (uint16_t)((uint16_t)raw[14u + u16_len * 2u] |
                               ((uint16_t)raw[15u + u16_len * 2u] << 8u));
    if (tail != 0u) return 0;
    if (all_latin1) {
        for (size_t i = 0u; i < u16_len; ++i) {
            out[i] = (char)raw[14u + i * 2u];
        }
        out[u16_len] = '\0';
        return 1;
    }
    size_t pos = 0u;
    for (size_t i = 0u; i < u16_len; ++i) {
        uint32_t cp = (uint32_t)((uint16_t)raw[14u + i * 2u] |
                                 ((uint16_t)raw[15u + i * 2u] << 8u));
        if (cp >= 0xd800u && cp <= 0xdbffu) {
            if (i + 1u >= u16_len) return 0;
            uint32_t lo = (uint32_t)((uint16_t)raw[14u + (i + 1u) * 2u] |
                                     ((uint16_t)raw[15u + (i + 1u) * 2u] << 8u));
            if (lo < 0xdc00u || lo > 0xdfffu) return 0;
            cp = 0x10000u + (((cp - 0xd800u) << 10u) | (lo - 0xdc00u));
            ++i;
        } else if (cp >= 0xdc00u && cp <= 0xdfffu) {
            return 0;
        }
        if (cp < 0x80u) {
            if (pos + 1u >= FX_SAFE_FORMAT_NAME_MAX) return 0;
            out[pos++] = (char)cp;
        } else if (cp < 0x800u) {
            if (pos + 2u >= FX_SAFE_FORMAT_NAME_MAX) return 0;
            out[pos++] = (char)(0xc0u | (cp >> 6u));
            out[pos++] = (char)(0x80u | (cp & 0x3fu));
        } else if (cp < 0x10000u) {
            if (pos + 3u >= FX_SAFE_FORMAT_NAME_MAX) return 0;
            out[pos++] = (char)(0xe0u | (cp >> 12u));
            out[pos++] = (char)(0x80u | ((cp >> 6u) & 0x3fu));
            out[pos++] = (char)(0x80u | (cp & 0x3fu));
        } else {
            if (pos + 4u >= FX_SAFE_FORMAT_NAME_MAX) return 0;
            out[pos++] = (char)(0xf0u | (cp >> 18u));
            out[pos++] = (char)(0x80u | ((cp >> 12u) & 0x3fu));
            out[pos++] = (char)(0x80u | ((cp >> 6u) & 0x3fu));
            out[pos++] = (char)(0x80u | (cp & 0x3fu));
        }
    }
    out[pos] = '\0';
    return pos > 0u;
}

static int join_path(char out[FX_SAFE_FORMAT_PATH_MAX], const char *dir, const char *name) {
    size_t dlen = 0u;
    while (dir[dlen]) {
        if (dlen + 2u >= FX_SAFE_FORMAT_PATH_MAX) return 0;
        out[dlen] = dir[dlen];
        ++dlen;
    }
    if (dlen == 0u) return 0;
    if (out[dlen - 1u] != '\\' && out[dlen - 1u] != '/') out[dlen++] = '\\';
    size_t nlen = 0u;
    while (name[nlen]) {
        if (dlen + nlen + 1u >= FX_SAFE_FORMAT_PATH_MAX) return 0;
        out[dlen + nlen] = name[nlen];
        ++nlen;
    }
    out[dlen + nlen] = '\0';
    return nlen > 0u;
}

#define FX_SAFE_FORMAT_NAME_POOL_BYTES 32768u
#define FX_SAFE_FORMAT_DIR_POOL_BYTES 16384u

typedef struct {
    char dir_pool[FX_SAFE_FORMAT_DIR_POOL_BYTES];
    uint32_t dir_off[FX_SAFE_FORMAT_MAX_DEPTH];
    uint32_t dir_used;
    uint8_t dir_attr[FX_SAFE_FORMAT_MAX_DEPTH];
    uint8_t dir_attr_known[FX_SAFE_FORMAT_MAX_DEPTH];
    char name_pool[FX_SAFE_FORMAT_NAME_POOL_BYTES];
    uint32_t name_off[FX_SAFE_FORMAT_BATCH];
    uint32_t name_used;
    uint8_t file_attr[FX_SAFE_FORMAT_BATCH];
    char child_dir[FX_SAFE_FORMAT_NAME_MAX];
    uint8_t child_dir_attr;
    char scratch[FX_SAFE_FORMAT_PATH_MAX];
    char name_buf[FX_SAFE_FORMAT_NAME_MAX];
    uint8_t raw[0x220];
} SafeFormatWork;
_Static_assert(sizeof(SafeFormatWork) <= 65536u, "SafeFormatWork heap budget");

static int ci_equal(const char *a, const char *b) {
    size_t i = 0u;
    while (a[i] && b[i]) {
        if (ascii_lower(a[i]) != ascii_lower(b[i])) return 0;
        ++i;
    }
    return a[i] == b[i];
}

/* Snapshot original directory attributes for a removable top-level media root
 * by scanning its parent directory (e.g. "A:\" for "A:\CLIPDATA") with a
 * bounded entry budget (FS-15 / FS-16). Returns 1 if captured, 0 otherwise. */
static int snapshot_root_attr(const FxSafeFormatIO *io, SafeFormatWork *w,
                              const char *root_path, uint8_t *attr_out) {
    size_t len = 0u;
    while (root_path[len]) ++len;
    if (len < 4u || len >= FX_SAFE_FORMAT_PATH_MAX) return 0;
    size_t slash = len;
    while (slash > 2u && root_path[slash - 1u] != '\\' && root_path[slash - 1u] != '/')
        --slash;
    if (slash <= 2u || slash >= len) return 0;
    const char *leaf = root_path + slash;
    /* Parent is "A:\" for direct drive children or "A:\SUB" for deeper roots. */
    size_t plen = (slash == 3u) ? 3u : (slash - 1u);
    if (plen >= FX_SAFE_FORMAT_PATH_MAX) return 0;
    memcpy(w->scratch, root_path, plen);
    w->scratch[plen] = '\0';

    int32_t fd = -1;
    uint32_t r = io->dir_open(w->scratch, &fd);
    if (r != 0u || fd < 0) return 0;

    int found = 0;
    uint32_t scans = 0u;
    for (;;) {
        if (++scans > FX_SAFE_FORMAT_SCAN_LIMIT) break;
        memset(w->raw, 0, sizeof(w->raw));
        r = io->dir_next(fd, w->raw);
        if (r != 0u) break;
        uint8_t attr = w->raw[0x20e];
        if (attr & 0x08u) continue;
        if (!extract_entry_name(w->raw, w->name_buf)) continue;
        if (ci_equal(w->name_buf, leaf)) {
            *attr_out = attr;
            found = 1;
            break;
        }
    }
    (void)io->dir_close(fd);
    return found;
}

static uint32_t clear_tree(const FxSafeFormatIO *io, SafeFormatWork *w, char drv,
                           const char *root, int remove_root) {
    if (!fx_safe_format_path_allowed_drive(root, drv, io->media_dirs, io->media_dir_count))
        return FX_SAFE_FORMAT_ERROR;
    int32_t probe = -1;
    uint32_t pr = io->dir_open(root, &probe);
    if (pr == FX_SAFE_FORMAT_MISSING) return 0u;
    if (pr != 0u || probe < 0) return pr ? pr : FX_SAFE_FORMAT_ERROR;
    if (io->dir_close(probe) != 0u) return FX_SAFE_FORMAT_ERROR;

    size_t rlen = 0u;
    while (root[rlen] && rlen + 1u < FX_SAFE_FORMAT_PATH_MAX) {
        w->scratch[rlen] = root[rlen];
        ++rlen;
    }
    if (root[rlen]) return FX_SAFE_FORMAT_ERROR;
    while (rlen > 3u && (w->scratch[rlen - 1u] == '\\' || w->scratch[rlen - 1u] == '/')) --rlen;
    w->scratch[rlen] = '\0';
    if (rlen + 1u > FX_SAFE_FORMAT_DIR_POOL_BYTES) return FX_SAFE_FORMAT_ERROR;
    memcpy(w->dir_pool, w->scratch, rlen + 1u);
    w->dir_off[0] = 0u;
    w->dir_used = (uint32_t)(rlen + 1u);
    w->dir_attr[0] = 0u;
    w->dir_attr_known[0] = remove_root ? (uint8_t)snapshot_root_attr(io, w, w->dir_pool, &w->dir_attr[0]) : 0u;

    uint32_t depth = 1u;
    uint32_t ops = 0u;
    while (depth > 0u) {
        if (++ops > FX_SAFE_FORMAT_OP_LIMIT) return FX_SAFE_FORMAT_ERROR;
        const char *cur = w->dir_pool + w->dir_off[depth - 1u];
        int32_t fd = -1;
        uint32_t r = io->dir_open(cur, &fd);
        if (r == FX_SAFE_FORMAT_MISSING) {
            w->dir_used = w->dir_off[depth - 1u];
            --depth;
            continue;
        }
        if (r != 0u || fd < 0) return r ? r : FX_SAFE_FORMAT_ERROR;

        uint32_t file_count = 0u;
        w->name_used = 0u;
        int has_subdir = 0;
        uint32_t scan_err = 0u;
        uint32_t scans = 0u;
        for (;;) {
            if (++scans > FX_SAFE_FORMAT_SCAN_LIMIT) {
                scan_err = FX_SAFE_FORMAT_ERROR;
                break;
            }
            memset(w->raw, 0, sizeof(w->raw));
            r = io->dir_next(fd, w->raw);
            if (r == FX_SAFE_FORMAT_DIR_END) break;
            if (r != 0u) { scan_err = r; break; }
            uint8_t attr = w->raw[0x20e];
            if (attr & 0x08u) continue; /* Volume label entry */
            if (!extract_entry_name(w->raw, w->name_buf)) {
                scan_err = FX_SAFE_FORMAT_ERROR;
                break;
            }
            if ((w->name_buf[0] == '.' && w->name_buf[1] == '\0') ||
                (w->name_buf[0] == '.' && w->name_buf[1] == '.' && w->name_buf[2] == '\0'))
                continue;
            if (attr & 0x10u) {
                if (!has_subdir) {
                    memcpy(w->child_dir, w->name_buf, sizeof(w->child_dir));
                    w->child_dir_attr = attr;
                    has_subdir = 1;
                }
                break;
            }
            if (file_count < FX_SAFE_FORMAT_BATCH) {
                uint32_t nlen = 0u;
                while (nlen < FX_SAFE_FORMAT_NAME_MAX && w->name_buf[nlen]) ++nlen;
                if (nlen >= FX_SAFE_FORMAT_NAME_MAX) { scan_err = FX_SAFE_FORMAT_ERROR; break; }
                uint32_t need = nlen + 1u;
                if (need > FX_SAFE_FORMAT_NAME_POOL_BYTES - w->name_used) {
                    /* Flush collected batch first when packed name pool fills; next pass continues. */
                    if (file_count > 0u) break;
                    scan_err = FX_SAFE_FORMAT_ERROR;
                    break;
                }
                w->name_off[file_count] = w->name_used;
                memcpy(w->name_pool + w->name_used, w->name_buf, need);
                w->name_used += need;
                w->file_attr[file_count] = attr;
                ++file_count;
                if (file_count == FX_SAFE_FORMAT_BATCH) break;
            }
        }
        uint32_t cr = io->dir_close(fd);
        if (scan_err != 0u) return scan_err;
        if (cr != 0u) return cr;

        /* Delete collected regular files while holding zero directory FCBs. */
        for (uint32_t i = 0u; i < file_count; ++i) {
            if (!join_path(w->scratch, cur, w->name_pool + w->name_off[i])) return FX_SAFE_FORMAT_ERROR;
            if (!fx_safe_format_path_allowed_drive(w->scratch, drv, io->media_dirs, io->media_dir_count))
                return FX_SAFE_FORMAT_ERROR;
            uint32_t cleared_val = (uint32_t)(w->file_attr[i] & ~0x01u);
            int cleared_attr = 0;
            if ((w->file_attr[i] & 0x01u) && io->setattr && io->setattr(w->scratch, cleared_val) == 0u)
                cleared_attr = 1;
            uint32_t ur = io->unlink(w->scratch);
            if (ur != 0u && !cleared_attr && io->setattr && io->setattr(w->scratch, cleared_val) == 0u) {
                cleared_attr = 1;
                ur = io->unlink(w->scratch);
            }
            if (ur != 0u) {
                if (cleared_attr && w->file_attr[i] != 0u && io->setattr)
                    (void)io->setattr(w->scratch, w->file_attr[i]);
                return ur;
            }
        }
        if (file_count > 0u) continue;

        if (has_subdir) {
            if (depth >= FX_SAFE_FORMAT_MAX_DEPTH) return FX_SAFE_FORMAT_ERROR;
            if (!join_path(w->scratch, cur, w->child_dir)) return FX_SAFE_FORMAT_ERROR;
            if (!fx_safe_format_path_allowed_drive(w->scratch, drv, io->media_dirs, io->media_dir_count))
                return FX_SAFE_FORMAT_ERROR;
            uint32_t plen = 0u;
            while (plen < FX_SAFE_FORMAT_PATH_MAX && w->scratch[plen]) ++plen;
            if (plen >= FX_SAFE_FORMAT_PATH_MAX || plen + 1u > FX_SAFE_FORMAT_DIR_POOL_BYTES - w->dir_used)
                return FX_SAFE_FORMAT_ERROR;
            w->dir_off[depth] = w->dir_used;
            memcpy(w->dir_pool + w->dir_used, w->scratch, plen + 1u);
            w->dir_used += plen + 1u;
            w->dir_attr[depth] = w->child_dir_attr;
            w->dir_attr_known[depth] = 1u;
            ++depth;
            continue;
        }

        /* Directory is now empty: clear READ_ONLY only when original attributes
         * were captured (FS-15) and restore them if rmdir still fails. */
        if (depth > 1u || remove_root) {
            uint8_t dattr = w->dir_attr[depth - 1u];
            uint32_t dclear = (uint32_t)(dattr & ~0x11u);
            int attr_known = w->dir_attr_known[depth - 1u] != 0u;
            int cleared_dir = 0;
            if (attr_known && (dattr & 0x01u) && io->setattr && io->setattr(cur, dclear) == 0u)
                cleared_dir = 1;
            uint32_t rr = io->rmdir(cur);
            if (rr != 0u && attr_known && !cleared_dir && io->setattr && io->setattr(cur, dclear) == 0u) {
                cleared_dir = 1;
                rr = io->rmdir(cur);
            }
            if (rr != 0u) {
                if (cleared_dir && (dattr & ~0x10u) != 0u && io->setattr)
                    (void)io->setattr(cur, dattr & ~0x10u);
                return rr;
            }
        }
        w->dir_used = w->dir_off[depth - 1u];
        --depth;
    }
    return 0u;
}

int fx_safe_format_handle(const FxSafeFormatIO *io, const char *drive, uint32_t *status_out) {
    if (!io || !status_out) return 0;
    char drv = normalize_drive(io->boot_drive);
    if (!is_slot0_drive(drive, drv)) return 0;
    if (io->enabled && !io->enabled()) return 0;
    /* Fail closed if Safe Format is enabled on slot 0 but any required IO callback is missing (P1-27). */
    if (!io->allocate || !io->release || !io->dir_open || !io->dir_next || !io->dir_close ||
        !io->unlink || !io->rmdir || !io->mkdir || !io->media_dirs || !io->media_dir_count) {
        *status_out = FX_SAFE_FORMAT_ERROR;
        return 1;
    }

    char fenestra_dir[16] = "A:\\FENESTRA";
    char dcim_dir[16] = "A:\\DCIM";
    fenestra_dir[0] = drv;
    dcim_dir[0] = drv;

    int32_t fdir = -1;
    uint32_t open_r = io->dir_open(fenestra_dir, &fdir);
    if (open_r == FX_SAFE_FORMAT_MISSING) return 0;
    if (open_r != 0u || fdir < 0) {
        *status_out = open_r ? open_r : FX_SAFE_FORMAT_ERROR;
        return 1;
    }
    uint32_t probe_close = io->dir_close(fdir);
    if (probe_close != 0u) {
        *status_out = probe_close;
        return 1;
    }

    SafeFormatWork *w = (SafeFormatWork *)io->allocate((uint32_t)sizeof(SafeFormatWork), 0u);
    if (!w) {
        *status_out = FX_SAFE_FORMAT_ERROR;
        return 1;
    }
    memset(w, 0, sizeof(*w));
    uint32_t status = 0u;
    for (uint32_t i = 0u; i < io->media_dir_count; ++i) {
        const char *dir = io->media_dirs[i];
        if (!dir) continue;
        int is_dcim = ci_prefix_boundary(dir, dcim_dir) &&
                      (dir[7] == '\0' || ((dir[7] == '\\' || dir[7] == '/') && dir[8] == '\0'));
        uint32_t r = clear_tree(io, w, drv, dir, !is_dcim);
        if (r != 0u) {
            status = r;
            break;
        }
    }
    if (status == 0u) {
        int32_t dfd = -1;
        uint32_t dr = io->dir_open(dcim_dir, &dfd);
        if (dr == FX_SAFE_FORMAT_MISSING) {
            status = io->mkdir(dcim_dir);
        } else if (dr == 0u && dfd >= 0) {
            uint32_t dclose = io->dir_close(dfd);
            if (dclose != 0u) status = dclose;
        } else {
            status = dr ? dr : FX_SAFE_FORMAT_ERROR;
        }
    }
    io->release(w);
    *status_out = status;
    return 1;
}
