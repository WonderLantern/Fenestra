#ifndef FENESTRA_SAFE_FORMAT_H
#define FENESTRA_SAFE_FORMAT_H

#include <stddef.h>
#include <stdint.h>

/* In-camera Safe Format Card protection (Option A, slot 0 'A:' exclusive):
 * Intercepts stock PrFILE2 format entrypoints (cmd 0x18 logical format and
 * cmd 0x1e MBR+partition format) ONLY when:
 *   1. Target drive is slot 0 ('A:' / 'a:'),
 *   2. Safe format protection is enabled (default On, toggleable in menu), and
 *   3. A:\FENESTRA exists and can be opened as a directory.
 *
 * When intercepted, deletes media contents inside the target's allowed media
 * directories (e.g. A:\DCIM, A:\CLIPDATA on ZR, A:\MISC), strictly preserving
 * A:\FENESTRA\ and A:\SAPPLED.BIN (and all other non-media files/directories),
 * ensures A:\DCIM exists, and returns 0 (stock FS OK) so post-format camera
 * notifications run normally. Never falls back to destructive stock format
 * once protection triggers on a card containing A:\FENESTRA\.
 */

#define FX_SAFE_FORMAT_ERROR UINT32_C(0x80005010)
#define FX_SAFE_FORMAT_MISSING UINT32_C(0x80000010)
#define FX_SAFE_FORMAT_DIR_END UINT32_C(0x80000030)
#define FX_SAFE_FORMAT_MAX_DEPTH 32u
#define FX_SAFE_FORMAT_NAME_MAX 768u
#define FX_SAFE_FORMAT_PATH_MAX 1024u
#define FX_SAFE_FORMAT_BATCH 256u
#define FX_SAFE_FORMAT_SCAN_LIMIT 65536u
#define FX_SAFE_FORMAT_OP_LIMIT 1048576u

typedef struct {
    int (*enabled)(void);
    void *(*allocate)(uint32_t bytes, uint32_t flags);
    void (*release)(void *memory);
    uint32_t (*dir_open)(const char *path, int32_t *fd);
    uint32_t (*dir_next)(int32_t fd, void *entry);
    uint32_t (*dir_close)(int32_t fd);
    uint32_t (*unlink)(const char *path);
    uint32_t (*rmdir)(const char *path);
    uint32_t (*mkdir)(const char *path);
    uint32_t (*setattr)(const char *path, uint32_t attr);
    const char *const *media_dirs;
    uint32_t media_dir_count;
    char boot_drive; /* Slot 0 drive letter ('A'..'Z'); 0 defaults to 'A'. */
} FxSafeFormatIO;

/* Returns 1 if path is strictly inside an allowed slot 0 media_dirs subtree
 * (with no ".." traversal or protected prefix). Returns 0 for protected or
 * disallowed paths (<drive>:\FENESTRA, <drive>:\SAPPLED.BIN, traversal, wrong
 * drive, or anything outside allowed media_dirs). */
int fx_safe_format_path_allowed_drive(const char *path, char boot_drive,
                                      const char *const *media_dirs, uint32_t count);
int fx_safe_format_path_allowed(const char *path, const char *const *media_dirs, uint32_t count);

/* Returns 1 if format was intercepted (result written to *status_out; caller
 * must NOT invoke stock format). Returns 0 to pass straight through to stock. */
int fx_safe_format_handle(const FxSafeFormatIO *io, const char *drive, uint32_t *status_out);

#endif
