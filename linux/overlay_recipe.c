/* Pure recipe/digest/mountinfo parsing and verified range composition for
 * fenestra-file-overlay. Zero mount namespace privileges required for tests. */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "overlay_recipe.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

_Static_assert(sizeof(off_t) >= 8, "64-bit off_t required for FNR2 overlays");

int fx_overlay_parse_digest(const char *text, uint8_t out[32]) {
    if (!text || !out || strlen(text) != 64u) return -1;
    for (size_t i = 0u; i < 32u; ++i) {
        unsigned value = 0u;
        for (size_t j = 0u; j < 2u; ++j) {
            unsigned char c = (unsigned char)text[2u * i + j];
            unsigned digit;
            if (c >= '0' && c <= '9') digit = (unsigned)(c - '0');
            else if (c >= 'a' && c <= 'f') digit = (unsigned)(c - 'a') + 10u;
            else if (c >= 'A' && c <= 'F') digit = (unsigned)(c - 'A') + 10u;
            else return -1;
            value = value * 16u + digit;
        }
        out[i] = (uint8_t)value;
    }
    return 0;
}

int fx_overlay_parse_max_bytes(const char *text, uint64_t *out) {
    if (!text || !out || !*text || text[0] == '-') {
        errno = EINVAL;
        return -1;
    }
    char *end = NULL;
    errno = 0;
    unsigned long long value = strtoull(text, &end, 10);
    if (errno || !end || *end || !value) {
        errno = EINVAL;
        return -1;
    }
    *out = (uint64_t)value;
    return 0;
}

int fx_overlay_unescape_mountinfo(const char *src, size_t len, char *dst, size_t cap) {
    if (!src || !dst || cap == 0u) {
        errno = EINVAL;
        return -1;
    }
    size_t out = 0u;
    for (size_t i = 0u; i < len; ++i) {
        char ch = src[i];
        if (ch == '\\') {
            if (i + 3u >= len) { errno = EILSEQ; return -1; }
            unsigned a = (unsigned)(unsigned char)src[i + 1u] - (unsigned)'0';
            unsigned b = (unsigned)(unsigned char)src[i + 2u] - (unsigned)'0';
            unsigned c = (unsigned)(unsigned char)src[i + 3u] - (unsigned)'0';
            if (a > 3u || b > 7u || c > 7u) { errno = EILSEQ; return -1; }
            ch = (char)((a << 6) | (b << 3) | c);
            if (ch == '\0') { errno = EILSEQ; return -1; }
            i += 3u;
        }
        if (out + 1u >= cap) { errno = ENAMETOOLONG; return -1; }
        dst[out++] = ch;
    }
    dst[out] = '\0';
    return 0;
}

int fx_overlay_mountinfo_line_matches(const char *line, const char *target_canon) {
    if (!line || !target_canon) {
        errno = EINVAL;
        return -1;
    }
    const char *p = line;
    /* Skip fields 1..4 (mount_id, parent_id, dev, root) to reach field 5 (mount_point). */
    for (int f = 0; f < 4; ++f) {
        const char *sp = strchr(p, ' ');
        if (!sp) { errno = EIO; return -1; }
        p = sp + 1;
    }
    const char *end = strchr(p, ' ');
    if (!end) { errno = EIO; return -1; }
    size_t flen = (size_t)(end - p);
    char stack_buf[512];
    char *mp = stack_buf;
    size_t cap = sizeof(stack_buf);
    if (flen + 1u > cap) {
        mp = malloc(flen + 1u);
        if (!mp) { errno = ENOMEM; return -1; }
        cap = flen + 1u;
    }
    int rc = fx_overlay_unescape_mountinfo(p, flen, mp, cap);
    int saved = errno;
    int matched = (rc == 0 && strcmp(mp, target_canon) == 0) ? 1 : 0;
    if (mp != stack_buf) free(mp);
    if (rc != 0) { errno = saved ? saved : EIO; return -1; }
    return matched;
}

ssize_t fx_overlay_read_retry(int fd, void *data, size_t bytes) {
    ssize_t result;
    do { result = read(fd, data, bytes); } while (result < 0 && errno == EINTR);
    return result;
}

int fx_overlay_copy_verified_fd(int source, int destination, const uint8_t expected[32], uint64_t limit) {
    uint8_t data[65536], actual[32];
    uint64_t copied = 0u;
    FxSha256 hash;
    fx_sha256_init(&hash);
    for (;;) {
        ssize_t bytes = read(source, data, sizeof(data));
        if (bytes < 0) { if (errno == EINTR) continue; return -1; }
        if (!bytes) break;
        if ((uint64_t)bytes > limit - copied) { errno = EFBIG; return -1; }
        copied += (uint64_t)bytes;
        if (expected && fx_sha256_update(&hash, data, (size_t)bytes) != FX_OK) { errno = EOVERFLOW; return -1; }
        size_t offset = 0u;
        while (offset < (size_t)bytes) {
            ssize_t done = write(destination, data + offset, (size_t)bytes - offset);
            if (done < 0) { if (errno == EINTR) continue; return -1; }
            if (!done) { errno = EIO; return -1; }
            offset += (size_t)done;
        }
    }
    if (expected) {
        fx_sha256_final(&hash, actual);
        if (memcmp(actual, expected, 32u)) { errno = EBADMSG; return -1; }
    }
    return 0;
}

int fx_overlay_read_recipe_fd(int fd, uint8_t *data, size_t bytes, const uint8_t expected[32]) {
    size_t loaded = 0u;
    FxSha256 hash;
    fx_sha256_init(&hash);
    while (loaded < bytes) {
        size_t chunk = bytes - loaded;
        if (chunk > 65536u) chunk = 65536u;
        ssize_t count = fx_overlay_read_retry(fd, data + loaded, chunk);
        if (count < 0) return -1;
        if (!count) { errno = EBADMSG; return -1; }
        if (fx_sha256_update(&hash, data + loaded, (size_t)count) != FX_OK) { errno = EOVERFLOW; return -1; }
        loaded += (size_t)count;
    }
    uint8_t extra, actual[32];
    ssize_t trailing = fx_overlay_read_retry(fd, &extra, 1u);
    if (trailing < 0) return -1;
    if (trailing) { errno = EBADMSG; return -1; }
    fx_sha256_final(&hash, actual);
    if (memcmp(expected, actual, sizeof(actual))) {
        errno = EBADMSG;
        return -1;
    }
    return 0;
}

int fx_overlay_write_fragment_fd(int fd, uint64_t offset, const uint8_t *data, uint64_t bytes) {
    if (offset > (uint64_t)INT64_MAX || bytes > (uint64_t)INT64_MAX - offset) {
        errno = EOVERFLOW;
        return -1;
    }
    uint64_t written = 0u;
    while (written < bytes) {
        size_t chunk = bytes - written > 65536u ? 65536u : (size_t)(bytes - written);
        ssize_t count = pwrite(fd, data + written, chunk, (off_t)(offset + written));
        if (count < 0) { if (errno == EINTR) continue; return -1; }
        if (!count) { errno = EIO; return -1; }
        written += (uint64_t)count;
    }
    return 0;
}

FxResult fx_overlay_read_snapshot_cb(void *context, uint64_t offset, void *data, uint32_t bytes, uint32_t *actual) {
    *actual = 0u;
    if (offset > (uint64_t)INT64_MAX) return FX_BOUNDS;
    int fd = *(const int *)context;
    ssize_t count;
    do { count = pread(fd, data, bytes, (off_t)offset); } while (count < 0 && errno == EINTR);
    if (count < 0) return FX_IO;
    *actual = (uint32_t)count;
    return FX_OK;
}

int fx_overlay_load_recipe_checked(int source, const struct stat *source_stat, const uint8_t digest[32],
                                   const uint8_t identity[32], uint64_t limit,
                                   uint8_t **recipe_out, uint64_t *recipe_bytes_out,
                                   FxOverlayRangeRegion64 *region_out) {
    if (source_stat->st_size < (off_t)FX_RANGE_HEADER_BYTES) {
        errno = EBADMSG;
        return -1;
    }
    if ((uint64_t)source_stat->st_size > SIZE_MAX || (uint64_t)source_stat->st_size > limit) {
        errno = EFBIG;
        return -1;
    }
    if (lseek(source, 0, SEEK_SET) < 0) return -1;
    uint64_t recipe_bytes = (uint64_t)source_stat->st_size;
    uint8_t *recipe = malloc((size_t)recipe_bytes);
    if (!recipe) return -1;
    if (fx_overlay_read_recipe_fd(source, recipe, (size_t)recipe_bytes, digest)) {
        int saved = errno;
        free(recipe);
        errno = saved;
        return -1;
    }
    FxOverlayRangeRegion64 region;
    FxResult selection = fx_overlay_ranges_region64(recipe, recipe_bytes, identity, &region);
    if (selection != FX_OK) {
        free(recipe);
        errno = selection == FX_EMPTY ? ENOENT : EBADMSG;
        return -1;
    }
    *recipe_out = recipe;
    *recipe_bytes_out = recipe_bytes;
    *region_out = region;
    return 0;
}

int fx_overlay_compose_ranges_loaded(const uint8_t *recipe, uint64_t recipe_bytes,
                                     const FxOverlayRangeRegion64 *region,
                                     int target, int stage, const struct stat *target_stat,
                                     const uint8_t identity[32], uint64_t limit) {
    if (target_stat->st_size <= 0) {
        errno = EBADMSG;
        return -1;
    }
    if ((uint64_t)target_stat->st_size > limit) {
        errno = EFBIG;
        return -1;
    }
    uint64_t snapshot_bytes = (uint64_t)target_stat->st_size;
    if (region->offset > snapshot_bytes || region->bytes > snapshot_bytes - region->offset) {
        errno = EBADMSG;
        return -1;
    }
    if (lseek(target, 0, SEEK_SET) < 0 || lseek(stage, 0, SEEK_SET) < 0) return -1;
    if (fx_overlay_copy_verified_fd(target, stage, NULL, limit)) return -1;
    struct stat after, copied;
    if (fstat(target, &after) || fstat(stage, &copied)) return -1;
    if (copied.st_size != target_stat->st_size || after.st_size != target_stat->st_size ||
        after.st_mtim.tv_sec != target_stat->st_mtim.tv_sec ||
        after.st_mtim.tv_nsec != target_stat->st_mtim.tv_nsec ||
        after.st_ctim.tv_sec != target_stat->st_ctim.tv_sec ||
        after.st_ctim.tv_nsec != target_stat->st_ctim.tv_nsec) {
        errno = ESTALE;
        return -1;
    }
    FxOverlayRangeOriginal64 original = {.bytes = region->bytes, .offset = region->offset};
    memcpy(original.application_sha256, identity, sizeof(original.application_sha256));
    FxOverlayRangeIO io = {.context = &stage, .read = fx_overlay_read_snapshot_cb};
    FxOverlayRangeView view;
    FxResult verified = fx_overlay_ranges_init_io64(&view, recipe, recipe_bytes, &original, &io);
    if (verified == FX_OK) {
        uint8_t scratch[4096];
        do { verified = fx_overlay_ranges_verify_io(&view, scratch, sizeof(scratch)); } while (verified == FX_BUSY);
    }
    if (verified != FX_OK) { errno = EBADMSG; return -1; }
    for (uint32_t i = 0u; i < view.segment_count; ++i) {
        uint64_t offset = 0u;
        uint64_t bytes = 0u;
        const uint8_t *fragment = NULL;
        if (fx_overlay_ranges_fragment64(&view, i, &offset, &fragment, &bytes) != FX_OK) {
            errno = EBADMSG;
            return -1;
        }
        if (offset > UINT64_MAX - region->offset) { errno = EOVERFLOW; return -1; }
        if (fx_overlay_write_fragment_fd(stage, region->offset + offset, fragment, bytes)) return -1;
    }
    return 0;
}
