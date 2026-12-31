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
#define FX_CARD_PAYLOAD_FLAG_PIE            UINT32_C(0x00000001)
#define FX_CARD_PAYLOAD_KNOWN_MANDATORY     FX_CARD_PAYLOAD_FLAG_PIE
#define FX_CARD_PIE_MAGIC                   UINT32_C(0x31495046) /* FPI1, little endian */
#define FX_CARD_PIE_HEADER_BYTES            24u
#define FX_CARD_PIE_MAX_BYTES               (16u * 1024u * 1024u)
#define FX_CARD_PAYLOAD_ADDRESS 0x401a0000
#define FX_CARD_PAYLOAD_CAPACITY 0x5d000
#define FX_CARD_READ_MAX (16u * 1024u * 1024u)

/* Loader runtime capability bits advertised via FxCardPayloadBoot.loader_flags
 * and FX_BOOT_LOADER_FLAGS_ADDRESS (+32 on FX_BOOT_CONTROL_ADDRESS). */
#define FX_CARD_BOOT_FLAG_EARLY_BARRIER  (1u << 0)
#define FX_CARD_BOOT_FLAG_COMMIT_LINEAR  (1u << 1)
#define FX_CARD_BOOT_FLAG_FNB3_EXT_HDR   (1u << 2)
#define FX_CARD_BOOT_FLAG_CONTROL_VER    (1u << 3)
#define FX_CARD_BOOT_FLAG_PIE_DDR        (1u << 4)
#define FX_CARD_BOOT_FLAG_MULTI_ROOT     (1u << 5)
#define FX_CARD_BOOT_FLAG_PROGRESS_LEASE (1u << 6)
#define FX_CARD_BOOT_V1_BYTES 48u
#define FX_CARD_BOOT_V2_MIN_BYTES 88u
#define FX_CARD_BOOT_V3_MIN_BYTES 144u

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
    void (*progress)(void *);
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
    /* v1.0 loader_abi = 3 PIE DDR runtime bounds & MMU RX/RW protector (offset 104+): */
    uint64_t image_base;
    uint32_t image_rx_bytes,image_mem_bytes;
    FxResult (*protect_rx)(uintptr_t base,uint32_t rx_bytes,uint32_t rw_bytes);
    uint64_t ddr_min,ddr_max;
} FxCardPayloadBoot;

_Static_assert(offsetof(FxCardPayloadBoot,loader_abi)==FX_CARD_BOOT_V1_BYTES,"Card payload boot v1 prefix");
_Static_assert(offsetof(FxCardPayloadBoot,header_extra)==FX_CARD_BOOT_V2_MIN_BYTES,"Card payload boot v2 prefix");
_Static_assert(offsetof(FxCardPayloadBoot,image_base)==104u,"Card payload boot v3 prefix");
_Static_assert(sizeof(FxCardPayloadBoot)==FX_CARD_BOOT_V3_MIN_BYTES,"Card payload boot ABI");

typedef void (*FxCardPayloadEntry)(const FxCardPayloadBoot *);

/* FNB3 base header (24 B; extensible via header_bytes in [24..256], 4B aligned).
 * crc32 covers [0..20) followed by [24..file_bytes), protecting the base header,
 * any optional extension bytes [24..header_bytes), and the entire flat image. */
typedef struct {
    uint32_t magic,header_bytes,image_bytes,entry_offset,flags,crc32;
} FxCardPayloadHeader;

/* FPI1 PIE header placed at FNB3 extension bytes [24..48) when
 * FX_CARD_PAYLOAD_FLAG_PIE is set. Flat image contains [0..rx_bytes) RX,
 * [rx_bytes..rx_bytes+rw_file_bytes) initialized RW, and reloc_count 32-bit
 * offsets to 64-bit R_AARCH64_RELATIVE slots at [reloc_offset..image_bytes). */
typedef struct {
    uint32_t magic,rx_bytes,rw_file_bytes,rw_mem_bytes,reloc_offset,reloc_count;
} FxCardPieHeader;

_Static_assert(sizeof(FxCardPayloadHeader)==FX_CARD_PAYLOAD_HEADER_BYTES,"Card payload header ABI");
_Static_assert(sizeof(FxCardPieHeader)==FX_CARD_PIE_HEADER_BYTES,"Card PIE header ABI");
uint32_t fx_card_payload_crc32(const void *,uint32_t bytes);
/* IEEE 802.3 CRC-32 over FNB3 file skipping the 4-byte crc32 word at [20..24). */
uint32_t fx_card_payload_file_crc32(const void *file,uint32_t file_bytes);
/* Convenience CRC-32 for a base 24-byte FNB3 header + contiguous flat image. */
uint32_t fx_card_payload_header_crc32(const FxCardPayloadHeader *,const void *image);
FxResult fx_card_payload_parse(const void *,uint32_t file_bytes,uint32_t capacity,FxCardPayloadHeader *);
/* Parse and bounds-check an FPI1 PIE header inside an already-verified FNB3 buffer. */
FxResult fx_card_pie_parse(const void *file,uint32_t file_bytes,const FxCardPayloadHeader *,FxCardPieHeader *);
/* Apply compact 32-bit R_AARCH64_RELATIVE offset table to a copied PIE image at runtime_base. */
FxResult fx_card_pie_relocate(uint8_t *image_rw,uint32_t file_data_bytes,uint64_t runtime_base,
                              const void *relocs_le32,uint32_t reloc_count);

/* The callback borrows the complete, closed file only during its invocation. */
FxResult fx_card_boot_read(const FxCardBootIO *,const char *path,uint32_t minimum,uint32_t maximum,
    uint32_t mount_timeout_ms,uint32_t load_timeout_ms,
    FxResult (*accept)(void *,const void *,uint32_t),void *context);

#endif
