#include "fenestra_module_lifecycle.h"
#include "fenestra_memory.h"

#if defined(__aarch64__) && defined(__clang__) && \
    (!defined(__BYTE_ORDER__) || __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__)
#if __has_builtin(__builtin_arm_rsr64) && __has_builtin(__builtin_arm_crc32d) && __has_builtin(__builtin_arm_crc32b)
#define FX_CACHE_HW_CRC32 1
typedef uint64_t FxCacheWord64 __attribute__((__may_alias__));
__attribute__((target("crc")))
static uint32_t crc32_hw(uint32_t crc, const uint8_t *p, uint32_t len) {
    if (!((uintptr_t)p & 7u)) {
        const FxCacheWord64 *w = (const FxCacheWord64 *)(const void *)p;
        while (len >= 8u) { crc = __builtin_arm_crc32d(crc, *w++); len -= 8u; }
        p = (const uint8_t *)w;
    }
    while (len--) crc = __builtin_arm_crc32b(crc, *p++);
    return crc;
}
#endif
#endif

static const uint32_t crc32_nibble[16] = {
    UINT32_C(0x00000000), UINT32_C(0x1db71064), UINT32_C(0x3b6e20c8), UINT32_C(0x26d930ac),
    UINT32_C(0x76dc4190), UINT32_C(0x6b6b51f4), UINT32_C(0x4db26158), UINT32_C(0x5005713c),
    UINT32_C(0xedb88320), UINT32_C(0xf00f9344), UINT32_C(0xd6d6a3e8), UINT32_C(0xcb61b38c),
    UINT32_C(0x9b64c2b0), UINT32_C(0x86d3d2d4), UINT32_C(0xa00ae278), UINT32_C(0xbdbdf21c)
};

static uint32_t crc32_update(uint32_t crc, const uint8_t *data, uint32_t len) {
    if (!len) return crc;
#ifdef FX_CACHE_HW_CRC32
    if ((__builtin_arm_rsr64("id_aa64isar0_el1") >> 16u) & 15u)
        return crc32_hw(crc, data, len);
#endif
    for (uint32_t i = 0u; i < len; ++i) {
        crc ^= data[i];
        crc = (crc >> 4u) ^ crc32_nibble[crc & 15u];
        crc = (crc >> 4u) ^ crc32_nibble[crc & 15u];
    }
    return crc;
}

static uint32_t cache_crc32(const uint8_t *buf, uint32_t bytes) {
    uint32_t crc = UINT32_C(0xFFFFFFFF);
    uint8_t zeros[4] = {0u, 0u, 0u, 0u};
    crc = crc32_update(crc, buf, 56u);
    crc = crc32_update(crc, zeros, 4u);
    crc = crc32_update(crc, buf + 60u, bytes - 60u);
    return ~crc;
}

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) {
    put32(p, (uint32_t)v); put32(p + 4u, (uint32_t)(v >> 32));
}
static uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint64_t get64(const uint8_t *p) {
    return (uint64_t)get32(p) | ((uint64_t)get32(p + 4u) << 32);
}

static int cstr_valid(const char *s, uint32_t cap) {
    if (!s || !s[0]) return 0;
    for (uint32_t i = 0u; i < cap; ++i)
        if (s[i] == '\0') return 1;
    return 0;
}

uint64_t fx_index_cache_fingerprint(const FxDiscoveredModule *entries, uint32_t count) {
    uint64_t h = UINT64_C(14695981039346656037);
    const uint64_t prime = UINT64_C(1099511628211);
    uint8_t cnt_b[4]; put32(cnt_b, count);
    for (uint32_t j = 0u; j < 4u; ++j) { h ^= cnt_b[j]; h *= prime; }
    if (!entries) return h;
    for (uint32_t i = 0u; i < count; ++i) {
        for (uint32_t j = 0u; j < FX_MODULE_FILE_BYTES && entries[i].file[j]; ++j) {
            h ^= (uint8_t)entries[i].file[j];
            h *= prime;
        }
        h ^= 0xffu; h *= prime;
        uint8_t sz_b[4]; put32(sz_b, entries[i].bytes);
        for (uint32_t j = 0u; j < 4u; ++j) { h ^= sz_b[j]; h *= prime; }
    }
    return h;
}

FxResult fx_index_cache_encode(const FxIndexCacheEntry *entries, uint32_t count,
                               const uint8_t target_sha256[32], uint64_t dir_fingerprint,
                               uint8_t *out, uint32_t capacity, uint32_t *bytes_out) {
    if (bytes_out) *bytes_out = 0u;
    if (!target_sha256 || !out || !bytes_out || count > FX_INDEX_CACHE_MAX || (count && !entries))
        return FX_ARGUMENT;
    uint32_t total = (uint32_t)sizeof(FxIndexCacheHeader) + count * (uint32_t)sizeof(FxIndexCacheEntry);
    if (capacity < total) return FX_BOUNDS;
    memset(out, 0, total);
    put32(out + 0u, FX_INDEX_CACHE_MAGIC);
    put32(out + 4u, FX_INDEX_CACHE_VERSION);
    put32(out + 8u, (uint32_t)sizeof(FxIndexCacheHeader));
    put32(out + 12u, count);
    memcpy(out + 16u, target_sha256, 32u);
    put64(out + 48u, dir_fingerprint);
    put32(out + 60u, 0u);
    for (uint32_t i = 0u; i < count; ++i) {
        if (!cstr_valid(entries[i].id, FX_MODULE_ID_BYTES) ||
            !cstr_valid(entries[i].file, FX_MODULE_FILE_BYTES) ||
            entries[i].lifecycle_tier > FX_MODULE_TIER_DORMANT ||
            entries[i].bytes <= FX_MODULE_HEADER)
            return FX_ARGUMENT;
        uint8_t *dst = out + sizeof(FxIndexCacheHeader) + i * sizeof(FxIndexCacheEntry);
        memcpy(dst + 0u, entries[i].id, FX_MODULE_ID_BYTES);
        memcpy(dst + 32u, entries[i].file, FX_MODULE_FILE_BYTES);
        put32(dst + 96u, entries[i].bytes);
        put32(dst + 100u, entries[i].image_bytes);
        put32(dst + 104u, entries[i].entry_abi);
        put32(dst + 108u, entries[i].required);
        put32(dst + 112u, entries[i].lifecycle_tier);
        put32(dst + 116u, entries[i].trigger_mask & FX_TRIGGER_KNOWN_MASK);
        put32(dst + 120u, entries[i].period_ms);
        put32(dst + 124u, entries[i].budget_ms);
        put64(dst + 128u, entries[i].optional);
        put32(dst + 136u, entries[i].stacks.native_bytes);
        put32(dst + 140u, entries[i].stacks.user_bytes);
        put32(dst + 144u, entries[i].boot_flags & FX_INDEX_CACHE_FLAGS_KNOWN);
        put32(dst + 148u, 0u);
    }
    put32(out + 56u, cache_crc32(out, total));
    *bytes_out = total;
    return FX_OK;
}

FxResult fx_index_cache_decode(const uint8_t *buf, uint32_t bytes,
                               const uint8_t target_sha256[32], uint64_t expected_fingerprint,
                               FxIndexCacheEntry *out, uint32_t max_entries, uint32_t *count_out) {
    if (count_out) *count_out = 0u;
    if (!buf || !target_sha256 || !count_out || (max_entries && !out)) return FX_ARGUMENT;
    if (bytes < (uint32_t)sizeof(FxIndexCacheHeader)) return FX_BOUNDS;
    if (get32(buf + 0u) != FX_INDEX_CACHE_MAGIC ||
        get32(buf + 4u) != FX_INDEX_CACHE_VERSION ||
        get32(buf + 8u) != (uint32_t)sizeof(FxIndexCacheHeader) ||
        get32(buf + 60u) != 0u)
        return FX_INTEGRITY;
    uint32_t count = get32(buf + 12u);
    if (count > FX_INDEX_CACHE_MAX || count > max_entries) return FX_BOUNDS;
    uint32_t expected_bytes = (uint32_t)sizeof(FxIndexCacheHeader) + count * (uint32_t)sizeof(FxIndexCacheEntry);
    if (bytes != expected_bytes) return FX_BOUNDS;
    if (memcmp(buf + 16u, target_sha256, 32u) != 0) return FX_INTEGRITY;
    if (get64(buf + 48u) != expected_fingerprint) return FX_INTEGRITY;
    if (get32(buf + 56u) != cache_crc32(buf, bytes)) return FX_INTEGRITY;
    for (uint32_t i = 0u; i < count; ++i) {
        const uint8_t *src = buf + sizeof(FxIndexCacheHeader) + i * sizeof(FxIndexCacheEntry);
        FxIndexCacheEntry e;
        memset(&e, 0, sizeof(e));
        memcpy(e.id, src + 0u, FX_MODULE_ID_BYTES);
        memcpy(e.file, src + 32u, FX_MODULE_FILE_BYTES);
        e.bytes = get32(src + 96u);
        e.image_bytes = get32(src + 100u);
        e.entry_abi = get32(src + 104u);
        e.required = get32(src + 108u);
        e.lifecycle_tier = get32(src + 112u);
        e.trigger_mask = get32(src + 116u) & FX_TRIGGER_KNOWN_MASK;
        e.period_ms = get32(src + 120u);
        e.budget_ms = get32(src + 124u);
        e.optional = get64(src + 128u);
        e.stacks.native_bytes = get32(src + 136u);
        e.stacks.user_bytes = get32(src + 140u);
        e.boot_flags = get32(src + 144u);
        e.reserved = get32(src + 148u);
        if (!cstr_valid(e.id, FX_MODULE_ID_BYTES) ||
            !cstr_valid(e.file, FX_MODULE_FILE_BYTES) ||
            e.lifecycle_tier > FX_MODULE_TIER_DORMANT ||
            e.bytes <= FX_MODULE_HEADER ||
            (e.boot_flags & ~FX_INDEX_CACHE_FLAGS_KNOWN) != 0u ||
            e.reserved != 0u ||
            ((e.stacks.native_bytes || e.stacks.user_bytes) && !fx_module_stacks_valid_v6(e.stacks)))
            return FX_INTEGRITY;
        out[i] = e;
    }
    *count_out = count;
    return FX_OK;
}

const FxIndexCacheEntry *fx_index_cache_find(const FxIndexCacheEntry *entries, uint32_t count,
                                             const char *file, uint32_t bytes) {
    if (!entries || !file) return 0;
    for (uint32_t i = 0u; i < count; ++i) {
        if (entries[i].bytes != bytes) continue;
        int match = 1;
        for (uint32_t j = 0u; j < FX_MODULE_FILE_BYTES; ++j) {
            if (entries[i].file[j] != file[j]) { match = 0; break; }
            if (!file[j]) break;
        }
        if (match) return &entries[i];
    }
    return 0;
}
