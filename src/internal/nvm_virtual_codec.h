#ifndef FENESTRA_INTERNAL_NVM_VIRTUAL_CODEC_H
#define FENESTRA_INTERNAL_NVM_VIRTUAL_CODEC_H
#include "fenestra_nvm_virtual.h"

/* Pure Layer-2 codec, path formatting, header validation, and A/B slot
 * arbitration helpers for Card-Backed Virtual NVM (A6a). Internal cross-TU
 * helpers use the fxi_ prefix so A1 filters them out of Core exports. */
enum {
    FX_NVM_LOAD_MISSING = 0,
    FX_NVM_LOAD_VALID = 1,
    FX_NVM_LOAD_CORRUPT = 2,
    FX_NVM_LOAD_UNCERTAIN = 3,
};

int fxi_nvm_valid_tag6(const char tag6[7]);
void fxi_nvm_build_dir_path(char drive, const char tag6[7], int with_tag, char out[64]);
int fxi_nvm_parse_slot_name(const char *name, uint32_t *block_id_out, uint32_t *slot_out);
FxResult fxi_nvm_validate_header(const FxNvmRecordHeader *hdr, uint32_t block_id,
                                 uint32_t expected_bytes, const uint8_t target_sha256[32]);
void fxi_nvm_encode_header(FxNvmRecordHeader *hdr, uint32_t block_id, uint64_t generation,
                           uint32_t erased, const uint8_t target_sha256[32],
                           const void *payload, uint32_t payload_bytes);
/* Returns -2 if either slot is UNCERTAIN, -1 if neither slot is VALID, or 0/1
 * selecting the highest-generation VALID slot. */
int fxi_nvm_pick_slot(int st0, const FxNvmRecordHeader *h0,
                      int st1, const FxNvmRecordHeader *h1);
uint32_t fxi_nvm_crc32_step(uint32_t crc, const void *data, uint32_t len);
/* Orders A/B slot unlinks so corrupt/older slots are always removed BEFORE the
 * valid higher-generation winner (preventing torn-clear generation resurrection). */
void fxi_nvm_clear_slot_order(int st0, const FxNvmRecordHeader *h0,
                              int st1, const FxNvmRecordHeader *h1,
                              uint32_t order_out[2]);

#endif
