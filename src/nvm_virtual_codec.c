#include "internal/nvm_virtual_codec.h"
#include "fenestra_memory.h"

static uint32_t crc32_update(uint32_t crc, const uint8_t *data, uint32_t len) {
    for (uint32_t i = 0u; i < len; ++i) {
        crc ^= data[i];
        for (uint32_t b = 0u; b < 8u; ++b)
            crc = (crc >> 1u) ^ (UINT32_C(0xedb88320) & (0u - (crc & 1u)));
    }
    return crc;
}

uint32_t fxi_nvm_crc32_step(uint32_t crc, const void *data, uint32_t len) {
    return data && len ? crc32_update(crc, (const uint8_t *)data, len) : crc;
}

uint32_t fx_nvm_virtual_crc32(const FxNvmRecordHeader *hdr, const void *payload, uint32_t bytes) {
    if (!hdr) return 0u;
    uint32_t crc = UINT32_C(0xffffffff);
    /* Hash header bytes [0..offsetof(crc32)) (all fields before crc32/reserved). */
    crc = crc32_update(crc, (const uint8_t *)hdr, (uint32_t)offsetof(FxNvmRecordHeader, crc32));
    if (payload && bytes)
        crc = crc32_update(crc, (const uint8_t *)payload, bytes);
    return ~crc;
}

static char hex_digit(uint32_t v) {
    v &= 15u;
    return (char)(v < 10u ? ('0' + v) : ('A' + (v - 10u)));
}

int fxi_nvm_valid_tag6(const char tag6[7]) {
    if (!tag6) return 0;
    for (uint32_t i = 0u; i < 6u; ++i) {
        char c = tag6[i];
        int ok = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'F') || (c >= 'a' && c <= 'f');
        if (!ok) return 0;
    }
    return tag6[6] == '\0';
}

void fxi_nvm_build_dir_path(char drive, const char tag6[7], int with_tag, char out[64]) {
    uint32_t pos = 0u;
    out[pos++] = drive;
    out[pos++] = ':';
    static const char base[] = "\\FENESTRA\\NVM";
    for (uint32_t i = 0u; base[i]; ++i) out[pos++] = base[i];
    if (with_tag) {
        out[pos++] = '\\';
        for (uint32_t i = 0u; i < 6u; ++i) {
            char c = tag6[i];
            if (c >= 'a' && c <= 'f') c = (char)(c - 'a' + 'A');
            out[pos++] = c;
        }
    }
    out[pos] = '\0';
}

int fx_nvm_virtual_path(char drive, const char tag6[7], uint32_t block_id,
                        uint32_t slot, char out[64]) {
    if (!out || drive < 'A' || drive > 'Z' || !fxi_nvm_valid_tag6(tag6) ||
        block_id == 0u || block_id > 0xffffu || slot > 1u)
        return 0;
    fxi_nvm_build_dir_path(drive, tag6, 1, out);
    uint32_t pos = 0u;
    while (out[pos]) ++pos;
    out[pos++] = '\\';
    out[pos++] = 'B';
    out[pos++] = '_';
    if (block_id <= 0xffu) {
        out[pos++] = hex_digit(block_id >> 4u);
        out[pos++] = hex_digit(block_id);
    } else {
        out[pos++] = hex_digit(block_id >> 12u);
        out[pos++] = hex_digit(block_id >> 8u);
        out[pos++] = hex_digit(block_id >> 4u);
        out[pos++] = hex_digit(block_id);
    }
    out[pos++] = '.';
    out[pos++] = (char)('0' + slot);
    out[pos] = '\0';
    return 1;
}

int fxi_nvm_parse_slot_name(const char *name, uint32_t *block_id_out, uint32_t *slot_out) {
    if (!name || !block_id_out || !slot_out || (name[0] != 'B' && name[0] != 'b') || name[1] != '_')
        return 0;
    uint32_t pos = 2u, digits = 0u, val = 0u;
    while (name[pos] && name[pos] != '.' && digits < 5u) {
        char c = name[pos++];
        uint32_t d;
        if (c >= '0' && c <= '9') d = (uint32_t)(c - '0');
        else if (c >= 'A' && c <= 'F') d = (uint32_t)(c - 'A' + 10);
        else if (c >= 'a' && c <= 'f') d = (uint32_t)(c - 'a' + 10);
        else return 0;
        val = (val << 4u) | d;
        ++digits;
    }
    if (name[pos] != '.' || (name[pos + 1u] != '0' && name[pos + 1u] != '1') || name[pos + 2u] != '\0')
        return 0;
    if (digits == 2u) { if (val == 0u || val > 0xffu) return 0; }
    else if (digits == 4u) { if (val <= 0xffu || val > 0xffffu) return 0; }
    else return 0;
    *block_id_out = val;
    *slot_out = (uint32_t)(name[pos + 1u] - '0');
    return 1;
}

FxResult fxi_nvm_validate_header(const FxNvmRecordHeader *hdr, uint32_t block_id,
                                 uint32_t expected_bytes, const uint8_t target_sha256[32]) {
    if (!hdr || !target_sha256) return FX_ARGUMENT;
    int is_erased = (hdr->flags & FX_NVM_VIRTUAL_FLAG_ERASED) != 0u;
    if (memcmp(hdr->magic, FX_NVM_VIRTUAL_MAGIC, 4u) != 0 ||
        hdr->version != FX_NVM_VIRTUAL_VERSION ||
        hdr->header_bytes != FX_NVM_VIRTUAL_HEADER_BYTES ||
        (hdr->flags & ~FX_NVM_VIRTUAL_FLAG_ERASED) != 0u ||
        hdr->reserved != 0u ||
        hdr->generation == 0u ||
        hdr->block_id != block_id ||
        memcmp(hdr->target_sha256, target_sha256, 32u) != 0 ||
        hdr->payload_bytes > FX_NVM_VIRTUAL_MAX_BLOCK_BYTES ||
        (is_erased && hdr->payload_bytes != 0u) ||
        (!is_erased && (!hdr->payload_bytes || (expected_bytes && hdr->payload_bytes != expected_bytes))))
        return FX_INTEGRITY;
    return FX_OK;
}

void fxi_nvm_encode_header(FxNvmRecordHeader *hdr, uint32_t block_id, uint64_t generation,
                           uint32_t erased, const uint8_t target_sha256[32],
                           const void *payload, uint32_t payload_bytes) {
    memset(hdr, 0, sizeof(*hdr));
    memcpy(hdr->magic, FX_NVM_VIRTUAL_MAGIC, 4u);
    hdr->version = FX_NVM_VIRTUAL_VERSION;
    hdr->header_bytes = FX_NVM_VIRTUAL_HEADER_BYTES;
    hdr->flags = erased ? FX_NVM_VIRTUAL_FLAG_ERASED : 0u;
    memcpy(hdr->target_sha256, target_sha256, 32u);
    hdr->generation = generation;
    hdr->block_id = block_id;
    hdr->payload_bytes = erased ? 0u : payload_bytes;
    hdr->crc32 = fx_nvm_virtual_crc32(hdr, erased ? NULL : payload, hdr->payload_bytes);
    hdr->reserved = 0u;
}

int fxi_nvm_pick_slot(int st0, const FxNvmRecordHeader *h0,
                      int st1, const FxNvmRecordHeader *h1) {
    if (st0 == FX_NVM_LOAD_UNCERTAIN || st1 == FX_NVM_LOAD_UNCERTAIN)
        return -2;
    int ok0 = (st0 == FX_NVM_LOAD_VALID) && h0 != NULL;
    int ok1 = (st1 == FX_NVM_LOAD_VALID) && h1 != NULL;
    if (ok0 && ok1) return (h1->generation > h0->generation) ? 1 : 0;
    if (ok0) return 0;
    if (ok1) return 1;
    return -1;
}

void fxi_nvm_clear_slot_order(int st0, const FxNvmRecordHeader *h0,
                              int st1, const FxNvmRecordHeader *h1,
                              uint32_t order_out[2]) {
    int pick = fxi_nvm_pick_slot(st0, h0, st1, h1);
    if (pick == 0 || (pick < 0 && st0 == FX_NVM_LOAD_VALID && st1 != FX_NVM_LOAD_VALID)) {
        order_out[0] = 1u;
        order_out[1] = 0u;
    } else {
        order_out[0] = 0u;
        order_out[1] = 1u;
    }
}
