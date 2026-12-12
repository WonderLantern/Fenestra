#include "fenestra_safe_format.h"
#include "fenestra_memory.h"

static char ascii_lower(char c) {
    return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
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

int fx_safe_format_path_allowed(const char *path, const char *const *media_dirs, uint32_t count) {
    if (!path || !media_dirs || !count) return 0;
    if ((path[0] != 'A' && path[0] != 'a') || path[1] != ':' || (path[2] != '\\' && path[2] != '/'))
        return 0;
    if (has_dotdot_segment(path)) return 0;
    /* Explicit defense-in-depth deny list for Fenestra and AnyZCam loader files. */
    if (ci_prefix_boundary(path, "A:\\FENESTRA") || ci_prefix_boundary(path, "A:\\SAPPLED.BIN"))
        return 0;
    for (uint32_t i = 0u; i < count; ++i) {
        if (media_dirs[i] && ci_prefix_boundary(path, media_dirs[i]))
            return 1;
    }
    return 0;
}

static int is_slot0_drive(const char *drive) {
    if (!drive) return 0;
    if (drive[0] != 'A' && drive[0] != 'a') return 0;
    return drive[1] == '\0' ||
           (drive[1] == ':' && (drive[2] == '\0' || ((drive[2] == '\\' || drive[2] == '/') && drive[3] == '\0')));
}

static int extract_entry_name(const uint8_t raw[0x220], char out[64]) {
    /* Prefer NUL-terminated 8.3 ASCII SFN when present (valid on FAT32 even for
     * long/non-ASCII names). If SFN bytes are non-ASCII or malformed, fall through
     * to check whether a valid ASCII UTF-16LE LFN is present (FS-10). */
    if (raw[0] != 0u) {
        size_t n = 0u;
        int sfn_ok = 1;
        while (n < 12u && raw[n]) {
            uint8_t c = raw[n];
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
    /* Fall back to UTF-16LE LFN (used on exFAT and LFN-only entries). */
    size_t n = 0u;
    while (n < 63u) {
        uint16_t ch = (uint16_t)((uint16_t)raw[14u + n * 2u] | ((uint16_t)raw[15u + n * 2u] << 8u));
        if (!ch) break;
        if (ch < 0x20u || ch >= 0x7fu || ch == '\\' || ch == '/') return 0;
        out[n++] = (char)ch;
    }
    if (!n) return 0;
    uint16_t tail = (uint16_t)((uint16_t)raw[14u + n * 2u] | ((uint16_t)raw[15u + n * 2u] << 8u));
    if (tail != 0u) return 0;
    out[n] = '\0';
    return 1;
}

static int join_path(char out[FX_SAFE_FORMAT_PATH_MAX], const char *dir, const char *name) {
    size_t dlen = 0u;
    while (dir[dlen]) {
        if (dlen + 2u >= FX_SAFE_FORMAT_PATH_MAX) return 0;
        out[dlen] = dir[dlen];
        ++dlen;
    }
    if (dlen == 0u) return 0;
    if (out[dlen - 1u] != '\\') out[dlen++] = '\\';
    size_t nlen = 0u;
    while (name[nlen]) {
        if (dlen + nlen + 1u >= FX_SAFE_FORMAT_PATH_MAX) return 0;
        out[dlen + nlen] = name[nlen];
        ++nlen;
    }
    out[dlen + nlen] = '\0';
    return nlen > 0u;
}

typedef struct {
    char stack[FX_SAFE_FORMAT_MAX_DEPTH][FX_SAFE_FORMAT_PATH_MAX];
    char files[FX_SAFE_FORMAT_BATCH][64];
    uint8_t file_attr[FX_SAFE_FORMAT_BATCH];
    char child_dir[64];
    char scratch[FX_SAFE_FORMAT_PATH_MAX];
    uint8_t raw[0x220];
} SafeFormatWork;

static uint32_t clear_tree(const FxSafeFormatIO *io, SafeFormatWork *w, const char *root, int remove_root) {
    if (!fx_safe_format_path_allowed(root, io->media_dirs, io->media_dir_count))
        return FX_SAFE_FORMAT_ERROR;
    int32_t probe = -1;
    uint32_t pr = io->dir_open(root, &probe);
    if (pr == FX_SAFE_FORMAT_MISSING) return 0u;
    if (pr != 0u || probe < 0) return pr ? pr : FX_SAFE_FORMAT_ERROR;
    if (io->dir_close(probe) != 0u) return FX_SAFE_FORMAT_ERROR;

    size_t rlen = 0u;
    while (root[rlen] && rlen + 1u < FX_SAFE_FORMAT_PATH_MAX) {
        w->stack[0][rlen] = root[rlen];
        ++rlen;
    }
    if (root[rlen]) return FX_SAFE_FORMAT_ERROR;
    w->stack[0][rlen] = '\0';

    uint32_t depth = 1u;
    uint32_t ops = 0u;
    while (depth > 0u) {
        if (++ops > FX_SAFE_FORMAT_OP_LIMIT) return FX_SAFE_FORMAT_ERROR;
        const char *cur = w->stack[depth - 1u];
        int32_t fd = -1;
        uint32_t r = io->dir_open(cur, &fd);
        if (r == FX_SAFE_FORMAT_MISSING) {
            --depth;
            continue;
        }
        if (r != 0u || fd < 0) return r ? r : FX_SAFE_FORMAT_ERROR;

        uint32_t file_count = 0u;
        int has_subdir = 0;
        uint32_t scan_err = 0u;
        for (;;) {
            memset(w->raw, 0, sizeof(w->raw));
            r = io->dir_next(fd, w->raw);
            if (r == FX_SAFE_FORMAT_DIR_END) break;
            if (r != 0u) { scan_err = r; break; }
            uint8_t attr = w->raw[0x20e];
            if (attr & 0x08u) continue; /* Volume label entry */
            char name[64];
            if (!extract_entry_name(w->raw, name)) {
                scan_err = FX_SAFE_FORMAT_ERROR;
                break;
            }
            if ((name[0] == '.' && name[1] == '\0') ||
                (name[0] == '.' && name[1] == '.' && name[2] == '\0'))
                continue;
            if (attr & 0x10u) {
                if (!has_subdir) {
                    memcpy(w->child_dir, name, sizeof(w->child_dir));
                    has_subdir = 1;
                }
                if (file_count > 0u) break;
                break;
            }
            if (file_count < FX_SAFE_FORMAT_BATCH) {
                memcpy(w->files[file_count], name, 64u);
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
            if (!join_path(w->scratch, cur, w->files[i])) return FX_SAFE_FORMAT_ERROR;
            if (!fx_safe_format_path_allowed(w->scratch, io->media_dirs, io->media_dir_count))
                return FX_SAFE_FORMAT_ERROR;
            int cleared_attr = 0;
            if ((w->file_attr[i] & 0x01u) && io->setattr) {
                (void)io->setattr(w->scratch, 0u);
                cleared_attr = 1;
            }
            uint32_t ur = io->unlink(w->scratch);
            if (ur != 0u && io->setattr) {
                (void)io->setattr(w->scratch, 0u);
                cleared_attr = 1;
                ur = io->unlink(w->scratch);
            }
            if (ur != 0u) {
                /* Best-effort restoration of prior FAT attributes when unlink fails (FS-14). */
                if (cleared_attr && w->file_attr[i] != 0u && io->setattr)
                    (void)io->setattr(w->scratch, w->file_attr[i]);
                return ur;
            }
        }
        if (file_count > 0u) continue;

        if (has_subdir) {
            if (depth >= FX_SAFE_FORMAT_MAX_DEPTH) return FX_SAFE_FORMAT_ERROR;
            if (!join_path(w->stack[depth], cur, w->child_dir)) return FX_SAFE_FORMAT_ERROR;
            if (!fx_safe_format_path_allowed(w->stack[depth], io->media_dirs, io->media_dir_count))
                return FX_SAFE_FORMAT_ERROR;
            ++depth;
            continue;
        }

        /* Directory is now empty. */
        if (depth > 1u || remove_root) {
            if (io->setattr) (void)io->setattr(cur, 0u);
            uint32_t rr = io->rmdir(cur);
            if (rr != 0u) return rr;
        }
        --depth;
    }
    return 0u;
}

int fx_safe_format_handle(const FxSafeFormatIO *io, const char *drive, uint32_t *status_out) {
    if (!io || !status_out || !is_slot0_drive(drive)) return 0;
    if (!io->allocate || !io->release || !io->dir_open || !io->dir_next || !io->dir_close ||
        !io->unlink || !io->rmdir || !io->mkdir || !io->media_dirs || !io->media_dir_count)
        return 0;
    if (io->enabled && !io->enabled()) return 0;

    /* Pass through to stock format ONLY when A:\FENESTRA is positively absent
     * (FX_SAFE_FORMAT_MISSING). Any probe error (FCB exhaustion, transient I/O,
     * invalid fd, or close failure) fails closed and blocks destructive format. */
    int32_t fdir = -1;
    uint32_t open_r = io->dir_open("A:\\FENESTRA", &fdir);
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

    /* From here on, A:\FENESTRA is confirmed present and protection is On:
     * NEVER fall back to destructive stock format on error! */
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
        int is_dcim = ci_prefix_boundary(dir, "A:\\DCIM") && dir[7] == '\0';
        uint32_t r = clear_tree(io, w, dir, !is_dcim);
        if (r != 0u) {
            status = r;
            break;
        }
    }
    if (status == 0u) {
        /* Ensure empty A:\DCIM exists and propagates any open/close/mkdir error. */
        int32_t dfd = -1;
        uint32_t dr = io->dir_open("A:\\DCIM", &dfd);
        if (dr == FX_SAFE_FORMAT_MISSING) {
            status = io->mkdir("A:\\DCIM");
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
