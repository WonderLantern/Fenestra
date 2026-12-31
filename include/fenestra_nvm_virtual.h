#ifndef FENESTRA_NVM_VIRTUAL_H
#define FENESTRA_NVM_VIRTUAL_H
#include "fenestra.h"
#include <stdatomic.h>

/* Card-backed Virtual NVM Shadow Store (SL-05).
 *
 * Prevents FEN-CASE-0001 (internal camera Flash boot loops) while preserving
 * user camera settings across Fenestra-enabled reboots:
 * - Internal SPI NOR writes/erases remain 100% suppressed once latched.
 * - DataService hooks ONLY touch the lock-protected in-RAM Shadow Cache
 *   (O(1) memcpy, zero PrFILE2 card I/O in hooks -> zero deadlock / lock
 *   inversion / stack overflow).
 * - On-card files live under <drive>:\FENESTRA\NVM\<TAG6>\B_<XX>.0/.1 (strict
 *   8.3 FAT32+exFAT names) with full 32-byte target_sha256 binding, monotonic
 *   generation counter, atomic A/B slot alternation, and IEEE CRC-32.
 * - At early boot (inside fx_port_nvm_guard_latch, before boot_settled / Create2nd),
 *   valid blocks are loaded from card into the Shadow Cache and replayed into their
 *   firmware-verified DataService PreparePhase RAM buffers. If activation occurs
 *   after boot_settled (Zero-Early deferred or mid-session ON_DEMAND launch),
 *   live PreparePhase RAM replay is suppressed (ram_writable returns 0) so live
 *   Nikon DataService RAM is never overwritten while NOR guard & Shadow Cache
 *   protection still activate cleanly.
 * - A background worker task flushes dirty blocks to the alternating A/B slot
 *   with debouncing during runtime and synchronously on shutdown cleanup. */
#define FX_NVM_VIRTUAL_MAGIC "FNVM"
#define FX_NVM_VIRTUAL_VERSION 1u
#define FX_NVM_VIRTUAL_FLAG_ERASED 1u
#define FX_NVM_VIRTUAL_HEADER_BYTES 72u
#define FX_NVM_VIRTUAL_MAX_BLOCKS 32u
#define FX_NVM_VIRTUAL_DEBOUNCE_MS 300u
#define FX_NVM_VIRTUAL_MAX_BLOCK_BYTES (2u * 1024u * 1024u)

enum {
    FX_NVM_STATUS_NORMAL = 0u,
    FX_NVM_STATUS_VOLATILE = 1u,
    FX_NVM_STATUS_VIRTUAL = 2u,
    FX_NVM_STATUS_CLEARING = 3u,
    FX_NVM_STATUS_CLEARED = 4u,
};

typedef struct {
    uint8_t magic[4];
    uint32_t version;
    uint32_t header_bytes;
    uint32_t flags;
    uint8_t target_sha256[32];
    uint64_t generation;
    uint32_t block_id;
    uint32_t payload_bytes;
    uint32_t crc32;
    uint32_t reserved;
} FxNvmRecordHeader;
_Static_assert(sizeof(FxNvmRecordHeader) == FX_NVM_VIRTUAL_HEADER_BYTES, "FNVM record header");

typedef struct {
    uint32_t block_id;
    uint32_t bytes;
    uintptr_t ram_addr;
} FxNvmReplaySpec;

typedef struct {
    void *(*allocate)(uint32_t, uint32_t);
    void (*release)(void *);
    int32_t (*open)(const char *path, uint32_t flags, uint32_t attr);
    uint32_t (*read)(int32_t fd, void *buf, uint32_t bytes, uint32_t *actual);
    uint32_t (*write)(int32_t fd, const void *buf, uint32_t bytes, uint32_t *actual, void *reserved);
    uint32_t (*close)(int32_t fd);
    uint32_t (*unlink)(const char *path);
    uint32_t (*mkdir)(const char *path);
    uint64_t (*now_ms)(void);
    int (*ram_writable)(uintptr_t addr, uint32_t bytes);
    char drive;
    char tag6[7];
    uint8_t target_sha256[32];
} FxNvmVirtualIO;

/* Optional directory pre-scan callbacks (Wave-6): avoid cold-boot FXCHK.0
 * write-probe and skip absent B_<XX>.0/.1 slot opens during activate.
 * dir_next returns 0 on entry, 1 on EOF, >1 on I/O error. */
typedef struct {
    uint32_t (*dir_open)(const char *path, int32_t *fd);
    uint32_t (*dir_next)(int32_t fd, char name_out[64]);
    uint32_t (*dir_close)(int32_t fd);
} FxNvmVirtualDirScan;

typedef struct {
    uint32_t block_id;
    uint32_t bytes;
    uint32_t capacity;
    uint32_t active_slot;
    uint32_t valid;
    uint32_t erased;
    uint32_t dirty;
    uint32_t replayed;
    uint64_t generation;
    uint64_t dirty_since_ms;
    uint8_t *data;
} FxNvmShadowSlot;

typedef struct {
    _Atomic uint32_t lock;
    _Atomic uint32_t active;
    _Atomic uint32_t card_healthy;
    _Atomic uint32_t cleared_state;
    _Atomic uint32_t dirty_count;
    _Atomic uint32_t write_errors;
    _Atomic uint32_t flush_count;
    uint32_t slot_count;
    FxNvmVirtualIO io;
    FxNvmShadowSlot slots[FX_NVM_VIRTUAL_MAX_BLOCKS];
} FxNvmVirtualStore;

/* Build "<drive>:\FENESTRA\NVM\<TAG6>\B_<XX>.<slot>" (8.3 FAT32+exFAT safe). */
int fx_nvm_virtual_path(char drive, const char tag6[7], uint32_t block_id,
                        uint32_t slot, char out[64]);

/* Compute IEEE 802.3 CRC-32 for FNVM records. */
uint32_t fx_nvm_virtual_crc32(const FxNvmRecordHeader *hdr, const void *payload, uint32_t bytes);

/* Activate Virtual NVM, load valid card A/B records into RAM Shadow Cache,
 * and replay matched PreparePhase blocks into verified DDR buffers. */
FxResult fx_nvm_virtual_activate(FxNvmVirtualStore *store, const FxNvmVirtualIO *io,
                                 const FxNvmReplaySpec *specs, uint32_t spec_count);
FxResult fx_nvm_virtual_activate_scanned(FxNvmVirtualStore *store, const FxNvmVirtualIO *io,
                                         const FxNvmVirtualDirScan *dir,
                                         const FxNvmReplaySpec *specs, uint32_t spec_count);

/* Hook-safe in-RAM Shadow Cache operations (ZERO card I/O!). */
int fx_nvm_virtual_write(FxNvmVirtualStore *store, uint32_t block_id, const void *src, uint32_t bytes);
int fx_nvm_virtual_erase(FxNvmVirtualStore *store, uint32_t block_id);
int fx_nvm_virtual_is_erased(FxNvmVirtualStore *store, uint32_t block_id);
/* Returns 1 if valid cached payload was copied into dst (exact bytes match), 0 otherwise. */
int fx_nvm_virtual_read(FxNvmVirtualStore *store, uint32_t block_id, void *dst, uint32_t bytes);

/* Background worker flush: writes dirty slots to alternating A/B card files.
 * force_all=0 applies FX_NVM_VIRTUAL_DEBOUNCE_MS; force_all=1 flushes immediately. */
FxResult fx_nvm_virtual_poll_flush(FxNvmVirtualStore *store, uint64_t now_ms, int force_all);

/* Delete all on-card A/B files for tracked/specified blocks and clear RAM Shadow Cache. */
FxResult fx_nvm_virtual_clear(FxNvmVirtualStore *store, const FxNvmReplaySpec *specs, uint32_t spec_count);

/* Current UI status derived directly from store state + guard latch. */
uint32_t fx_nvm_virtual_status(const FxNvmVirtualStore *store, int guard_active, int clearing);

#endif
