#ifndef FENESTRA_NOR_FILE_H
#define FENESTRA_NOR_FILE_H
#include "fenestra.h"

/* Self-describing external .nor substitution file format (FNOR v1 & v2).
 *
 * FNOR v1 / single-target v2 layout:
 *   [0 .. 95]                         FxNorFileHeader (96 B)
 *   [header_bytes .. +entry_count*64) FxNorManifestEntry[] (sorted by nor_offset, non-overlapping)
 *   [manifest_end .. file_bytes)      Contiguous replacement payload bytes
 *
 * FNOR v2 multi-target layout (version == 2, flags & FX_NOR_FILE_FLAG_MULTI_TARGET):
 *   [0 .. 95]                         FxNorFileHeader (entry_count = target_count, target_sha256 = 0)
 *   [header_bytes .. +target_count*64) FxNorTargetEntry[] (unique target_sha256, non-overlapping slices)
 *   For each target t:
 *     [t.manifest_offset .. +t.entry_count*64) FxNorManifestEntry[]
 *     [t.payload_offset .. +t.payload_bytes)   Contiguous replacement payload bytes
 *
 * payload_sha256 covers the entire body [96 .. file_bytes). */
#define FX_NOR_FILE_MAGIC "FNOR"
#define FX_NOR_FILE_VERSION 1u
#define FX_NOR_FILE_VERSION_2 2u
#define FX_NOR_FILE_HEADER_BYTES 96u
#define FX_NOR_FILE_HEADER_MAX 256u
#define FX_NOR_FILE_FLAG_MULTI_TARGET 1u
#define FX_NOR_FILE_FLAG_MANDATORY_MASK UINT32_C(0x0000ffff)
#define FX_NOR_TARGET_ENTRY_BYTES 64u
#define FX_NOR_FILE_MAX_TARGETS 64u
#define FX_NOR_ENTRY_BYTES 64u
#define FX_NOR_FILE_MAX_ENTRIES 65536u
#define FX_NOR_ENTRY_HAS_ORIG_SHA 1u
#define FX_NOR_ENTRY_LIVE_DATA 2u
#define FX_NOR_ENTRY_FLAG_MANDATORY_MASK UINT32_C(0x0000ffff)

typedef struct {
    uint8_t magic[4];
    uint32_t version, header_bytes, flags;
    uint8_t target_sha256[32];
    uint8_t payload_sha256[32];
    uint64_t file_bytes;
    uint32_t entry_count, reserved;
} FxNorFileHeader;
_Static_assert(sizeof(FxNorFileHeader) == FX_NOR_FILE_HEADER_BYTES, "FNOR header");

typedef struct {
    uint8_t target_sha256[32];
    uint64_t manifest_offset;
    uint64_t payload_offset;
    uint64_t payload_bytes;
    uint32_t entry_count;
    uint32_t flags;
} FxNorTargetEntry;
_Static_assert(sizeof(FxNorTargetEntry) == FX_NOR_TARGET_ENTRY_BYTES, "FNOR v2 target entry");

typedef struct {
    uint64_t nor_offset;
    uint64_t payload_offset;
    uint32_t bytes, flags;
    uint8_t original_sha256[32];
    uint64_t reserved;
} FxNorManifestEntry;
_Static_assert(sizeof(FxNorManifestEntry) == FX_NOR_ENTRY_BYTES, "FNOR manifest entry");

/* Tiny FX_READ declaration segment embedded in any .wlm (EL0 v1-v3 or EL1 v4).
 * Zero NOR payload lives inside .wlm; the module only declares external .nor files. */
#define FX_NOR_DECL_MAGIC "FND1"
#define FX_NOR_DECL_VERSION 1u
#define FX_NOR_DECL_HEADER_BYTES 16u
#define FX_NOR_DECL_ENTRY_BYTES 168u
#define FX_NOR_DECL_MAX_FILES 128u
#define FX_NOR_DECL_PATH_BYTES 128u
#define FX_NOR_DECL_HAS_SHA256 1u
#define FX_NOR_DECL_OPTIONAL 2u

typedef struct {
    uint8_t magic[4];
    uint32_t version, total_bytes, count;
} FxNorDeclHeader;
_Static_assert(sizeof(FxNorDeclHeader) == FX_NOR_DECL_HEADER_BYTES, "FND1 v1 header");

typedef struct {
    uint32_t flags, reserved;
    uint8_t sha256[32];
    char path[FX_NOR_DECL_PATH_BYTES];
} FxNorDeclEntry;
_Static_assert(sizeof(FxNorDeclEntry) == FX_NOR_DECL_ENTRY_BYTES, "FND1 v1 entry");

/* Validates a declared relative .nor path and builds "<drive>:\FENESTRA\<path>".
 * Allows ASCII subpaths like "patch.nor" or "mods/dcg.nor", rejects "..",
 * empty stems (".nor" / "dir/.nor"), non-zero padding after NUL,
 * leading/trailing/double slashes, drive colons, control chars, or non-.nor suffix. */
static inline int fx_path_is_windows_reserved(const char *seg, uint32_t seg_len) {
    uint32_t stem = 0u;
    while (stem < seg_len && seg[stem] != '.') ++stem;
    while (stem && seg[stem - 1u] == ' ') --stem;
    char low[5];
    if (stem < 3u || stem > 4u) return 0;
    for (uint32_t i = 0u; i < stem; ++i) {
        char ch = seg[i];
        low[i] = (ch >= 'A' && ch <= 'Z') ? (char)(ch + 32) : ch;
    }
    low[stem] = '\0';
    if (stem == 3u)
        return (low[0] == 'c' && low[1] == 'o' && low[2] == 'n') ||
               (low[0] == 'p' && low[1] == 'r' && low[2] == 'n') ||
               (low[0] == 'a' && low[1] == 'u' && low[2] == 'x') ||
               (low[0] == 'n' && low[1] == 'u' && low[2] == 'l');
    return ((low[0] == 'c' && low[1] == 'o' && low[2] == 'm') ||
            (low[0] == 'l' && low[1] == 'p' && low[2] == 't')) &&
           low[3] >= '1' && low[3] <= '9';
}

static inline int fx_nor_decl_native_path_drive(char drive, const char path[FX_NOR_DECL_PATH_BYTES], char out[160]) {
    if (!path || !out || drive < 'A' || drive > 'Z') return 0;
    uint32_t len = 0u;
    while (len < FX_NOR_DECL_PATH_BYTES && path[len]) ++len;
    if (len < 5u || len >= FX_NOR_DECL_PATH_BYTES) return 0;
    /* Require canonical zero-padded tail after NUL (P1-10). */
    for (uint32_t i = len; i < FX_NOR_DECL_PATH_BYTES; ++i)
        if (path[i]) return 0;
    /* Require .nor suffix (case-insensitive ASCII). */
    char e0 = path[len - 4u], e1 = path[len - 3u], e2 = path[len - 2u], e3 = path[len - 1u];
    if (e0 != '.' || (e1 != 'n' && e1 != 'N') || (e2 != 'o' && e2 != 'O') || (e3 != 'r' && e3 != 'R'))
        return 0;
    out[0] = drive;
    static const char suffix[] = ":\\FENESTRA\\";
    for (uint32_t i = 0u; i < 11u; ++i) out[1u + i] = suffix[i];
    uint32_t seg_start = 0u;
    for (uint32_t i = 0u; i < len; ++i) {
        unsigned char c = (unsigned char)path[i];
        if (c < 0x20u || c >= 0x7fu || c == ':' || c == '*' || c == '?' || c == '"' ||
            c == '<' || c == '>' || c == '|')
            return 0;
        if (c == '/' || c == '\\') {
            uint32_t seg_len = i - seg_start;
            if (!seg_len) return 0;
            if ((seg_len == 1u && path[seg_start] == '.') ||
                (seg_len == 2u && path[seg_start] == '.' && path[seg_start + 1u] == '.') ||
                path[i - 1u] == '.' || path[i - 1u] == ' ' ||
                fx_path_is_windows_reserved(path + seg_start, seg_len))
                return 0;
            out[12u + i] = '\\';
            seg_start = i + 1u;
        } else {
            out[12u + i] = (char)c;
        }
    }
    uint32_t last_len = len - seg_start;
    /* Require non-empty filename stem before ".nor" (rejects ".nor" / "dir/.nor") and reject reserved device names. */
    if (last_len <= 4u || path[len - 1u] == '.' || path[len - 1u] == ' ' ||
        fx_path_is_windows_reserved(path + seg_start, last_len))
        return 0;
    out[12u + len] = '\0';
    return 1;
}

static inline int fx_nor_decl_native_path(const char path[FX_NOR_DECL_PATH_BYTES], char out[160]) {
    return fx_nor_decl_native_path_drive('A', path, out);
}

#endif
