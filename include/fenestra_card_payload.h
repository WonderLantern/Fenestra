#ifndef FENESTRA_CARD_PAYLOAD_H
#define FENESTRA_CARD_PAYLOAD_H

#include "fenestra_text.h"

#define FX_CARD_PAYLOAD_ABI 1u
#define FX_CARD_PAYLOAD_MAGIC UINT32_C(0x33424e46) /* FNB3, little endian */
#define FX_CARD_PAYLOAD_DRAFT_MAGIC UINT32_C(0x32424e46) /* FNB2 pre-release draft, rejected */
#define FX_CARD_PAYLOAD_LEGACY_MAGIC UINT32_C(0x31424e46) /* FNB1 legacy, rejected */
#define FX_CARD_PAYLOAD_FILENAME "BOOT.BIN"
#define FX_CARD_PAYLOAD_PATH "A:\\FENESTRA\\BOOT.BIN"
#define FX_CARD_PAYLOAD_HEADER_BYTES 24u
#define FX_CARD_PAYLOAD_HEADER_MAX 256u
/* Flags split: bits [0..15] are mandatory (unknown bits fail closed with
 * FX_CAPABILITY); bits [16..31] are advisory metadata flags ignored by older
 * loaders so future v1.x extensions can append header metadata [24..header_bytes)
 * without forcing a NOR loader re-flash. */
#define FX_CARD_PAYLOAD_FLAG_MANDATORY_MASK UINT32_C(0x0000ffff)
#define FX_CARD_PAYLOAD_ADDRESS 0x401a0000
#define FX_CARD_PAYLOAD_CAPACITY 0x5d000
#define FX_CARD_READ_MAX (16u * 1024u * 1024u)

/* Loader runtime capability bits advertised via FxCardPayloadBoot.loader_flags
 * and FX_BOOT_LOADER_FLAGS_ADDRESS (+32 on FX_BOOT_CONTROL_ADDRESS). */
#define FX_CARD_BOOT_FLAG_EARLY_BARRIER (1u << 0)
#define FX_CARD_BOOT_FLAG_COMMIT_LINEAR (1u << 1)
#define FX_CARD_BOOT_FLAG_FNB3_EXT_HDR  (1u << 2)
#define FX_CARD_BOOT_FLAG_CONTROL_VER   (1u << 3)
#define FX_CARD_BOOT_V1_BYTES 48u
#define FX_CARD_BOOT_V2_MIN_BYTES 88u

typedef enum {
    FX_CARD_MOUNT_PENDING, FX_CARD_MOUNT_READY, FX_CARD_MOUNT_FAILED
} FxCardMountState;

typedef struct {
    void *context;
    FxCardMountState (*mount_state)(void *);
    uint64_t (*clock_ms)(void *);
    FxResult (*wait_ms)(void *,uint32_t);
    void *(*allocate)(void *,uint32_t);
    void (*release)(void *,void *);
    uintptr_t reserved;
    FxTextFiles files;
    uint32_t missing_file_error;
} FxCardBootIO;

/* Borrowed for the duration of entry. The I/O table provides read access.
 * Any additional copy must fit in the arena and start on a page boundary.
 * Consumers check boot->bytes before reading loader_abi+ extension fields. */
typedef struct {
    uint32_t abi,bytes;
    const FxCardBootIO *io;
    const char *target;
    const uint8_t *application;
    uint32_t image_bytes,capacity;
    FxResult (*copy)(uint32_t offset,const void *data,uint32_t bytes);
    /* v1.0 loader_abi = 2 runtime negotiation & Day-0 layout fields (offset 48+): */
    uint32_t loader_abi,loader_flags;
    uint64_t arena_address,control_address,alias_address;
    uint32_t boot_drive,payload_flags;
    /* Borrowed FNB3 extension metadata [24..header_bytes) valid during entry(). */
    const void *header_extra;
    uint32_t header_extra_bytes,reserved;
} FxCardPayloadBoot;

_Static_assert(offsetof(FxCardPayloadBoot,loader_abi)==FX_CARD_BOOT_V1_BYTES,"Card payload boot v1 prefix");
_Static_assert(offsetof(FxCardPayloadBoot,header_extra)==FX_CARD_BOOT_V2_MIN_BYTES,"Card payload boot v2 prefix");
_Static_assert(sizeof(FxCardPayloadBoot)==104u,"Card payload boot ABI");

typedef void (*FxCardPayloadEntry)(const FxCardPayloadBoot *);

/* FNB3 base header (24 B; extensible via header_bytes in [24..256], 4B aligned).
 * crc32 covers [0..20) followed by [24..file_bytes), protecting the base header,
 * any optional extension bytes [24..header_bytes), and the entire flat image. */
typedef struct {
    uint32_t magic,header_bytes,image_bytes,entry_offset,flags,crc32;
} FxCardPayloadHeader;

_Static_assert(sizeof(FxCardPayloadHeader)==FX_CARD_PAYLOAD_HEADER_BYTES,"Card payload header ABI");
uint32_t fx_card_payload_crc32(const void *,uint32_t bytes);
/* IEEE 802.3 CRC-32 over FNB3 file skipping the 4-byte crc32 word at [20..24). */
uint32_t fx_card_payload_file_crc32(const void *file,uint32_t file_bytes);
/* Convenience CRC-32 for a base 24-byte FNB3 header + contiguous flat image. */
uint32_t fx_card_payload_header_crc32(const FxCardPayloadHeader *,const void *image);
FxResult fx_card_payload_parse(const void *,uint32_t file_bytes,uint32_t capacity,FxCardPayloadHeader *);

/* The callback borrows the complete, closed file only during its invocation. */
FxResult fx_card_boot_read(const FxCardBootIO *,const char *path,uint32_t minimum,uint32_t maximum,
    uint32_t mount_timeout_ms,uint32_t load_timeout_ms,
    FxResult (*accept)(void *,const void *,uint32_t),void *context);

#endif
