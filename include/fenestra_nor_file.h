#ifndef FENESTRA_NOR_FILE_H
#define FENESTRA_NOR_FILE_H
#include "fenestra.h"

/* Self-describing external .nor substitution file format (FNOR v1).
 * Layout:
 *   [0 .. 95]                         FxNorFileHeader (96 B)
 *   [96 .. 96 + entry_count * 64)     FxNorManifestEntry[] (sorted by nor_offset, non-overlapping)
 *   [manifest_end .. file_bytes)      Contiguous replacement payload bytes
 * payload_sha256 covers the entire body [header_bytes .. file_bytes) (manifest + payload). */
#define FX_NOR_FILE_MAGIC "FNOR"
#define FX_NOR_FILE_VERSION 1u
#define FX_NOR_FILE_HEADER_BYTES 96u
#define FX_NOR_ENTRY_BYTES 64u
#define FX_NOR_FILE_MAX_ENTRIES 4096u
#define FX_NOR_ENTRY_HAS_ORIG_SHA 1u

typedef struct {
    uint8_t magic[4];
    uint32_t version, header_bytes, flags;
    uint8_t target_sha256[32];
    uint8_t payload_sha256[32];
    uint64_t file_bytes;
    uint32_t entry_count, reserved;
} FxNorFileHeader;
_Static_assert(sizeof(FxNorFileHeader) == FX_NOR_FILE_HEADER_BYTES, "FNOR v1 header");

typedef struct {
    uint64_t nor_offset;
    uint64_t payload_offset;
    uint32_t bytes, flags;
    uint8_t original_sha256[32];
    uint64_t reserved;
} FxNorManifestEntry;
_Static_assert(sizeof(FxNorManifestEntry) == FX_NOR_ENTRY_BYTES, "FNOR v1 manifest entry");

/* Tiny FX_READ declaration segment embedded in any .wlm (EL0 v1-v3 or EL1 v4).
 * Zero NOR payload lives inside .wlm; the module only declares external .nor files. */
#define FX_NOR_DECL_MAGIC "FND1"
#define FX_NOR_DECL_VERSION 1u
#define FX_NOR_DECL_HEADER_BYTES 16u
#define FX_NOR_DECL_ENTRY_BYTES 168u
#define FX_NOR_DECL_MAX_FILES 32u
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

/* Validates a declared relative .nor path and builds "A:\FENESTRA\<path>".
 * Allows ASCII subpaths like "patch.nor" or "mods/dcg.nor", rejects "..",
 * leading/trailing/double slashes, drive colons, control chars, or non-.nor suffix. */
static inline int fx_nor_decl_native_path(const char path[FX_NOR_DECL_PATH_BYTES], char out[160]) {
    if (!path || !out) return 0;
    uint32_t len = 0u;
    while (len < FX_NOR_DECL_PATH_BYTES && path[len]) ++len;
    if (len < 5u || len >= FX_NOR_DECL_PATH_BYTES) return 0;
    /* Require .nor suffix (case-insensitive ASCII). */
    char e0 = path[len - 4u], e1 = path[len - 3u], e2 = path[len - 2u], e3 = path[len - 1u];
    if (e0 != '.' || (e1 != 'n' && e1 != 'N') || (e2 != 'o' && e2 != 'O') || (e3 != 'r' && e3 != 'R'))
        return 0;
    static const char prefix[] = "A:\\FENESTRA\\";
    for (uint32_t i = 0u; i < 12u; ++i) out[i] = prefix[i];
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
                (seg_len == 2u && path[seg_start] == '.' && path[seg_start + 1u] == '.'))
                return 0;
            out[12u + i] = '\\';
            seg_start = i + 1u;
        } else {
            out[12u + i] = (char)c;
        }
    }
    uint32_t last_len = len - seg_start;
    if (!last_len || (last_len == 1u && path[seg_start] == '.') ||
        (last_len == 2u && path[seg_start] == '.' && path[seg_start + 1u] == '.'))
        return 0;
    out[12u + len] = '\0';
    return 1;
}

#endif
