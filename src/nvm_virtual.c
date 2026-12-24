#include "fenestra_nvm_virtual.h"
#include "fenestra_memory.h"

#if defined(__aarch64__)
static inline void nvm_yield(void) { __asm__ volatile("yield" ::: "memory"); }
static inline void nvm_dmb(void) { __asm__ volatile("dmb ish" ::: "memory"); }
#else
static inline void nvm_yield(void) {}
static inline void nvm_dmb(void) {}
#endif

#define FX_NVM_ACTIVE_BIT 1u
#define FX_NVM_IO_LOCK_BIT 2u
#define FX_NVM_INIT_BIT 4u
#define FX_NVM_DROPPED_WRITE_BIT 8u
#define FX_NVM_EPOCH_INC 16u
#define FX_NVM_SLOT_UNCERTAIN_BIT 2u

enum {
    FX_NVM_LOAD_MISSING = 0,
    FX_NVM_LOAD_VALID = 1,
    FX_NVM_LOAD_CORRUPT = 2,
    FX_NVM_LOAD_UNCERTAIN = 3,
};

static void lock_enter(FxNvmVirtualStore *s) {
    while (atomic_exchange_explicit(&s->lock, 1u, memory_order_acquire))
        nvm_yield();
}
static void lock_leave(FxNvmVirtualStore *s) {
    atomic_store_explicit(&s->lock, 0u, memory_order_release);
}
static int store_is_active(const FxNvmVirtualStore *s) {
    return (atomic_load_explicit(&s->active, memory_order_acquire) & FX_NVM_ACTIVE_BIT) != 0u;
}
/* Non-blocking try-lock on store->active bit 1 (preserving FxNvmVirtualStore ABI).
 * Never spins with CPU yield across blocking PrFILE2 card I/O so a high-priority
 * shutdown task cannot starve a lower-priority holder (C-02). */
static int io_lock_try_acquire(FxNvmVirtualStore *s) {
    for (;;) {
        uint32_t cur = atomic_load_explicit(&s->active, memory_order_acquire);
        if (!(cur & FX_NVM_ACTIVE_BIT) || (cur & FX_NVM_IO_LOCK_BIT))
            return 0;
        if (atomic_compare_exchange_weak_explicit(
                &s->active, &cur, cur | FX_NVM_IO_LOCK_BIT,
                memory_order_acquire, memory_order_relaxed))
            return 1;
    }
}
static void io_lock_release(FxNvmVirtualStore *s) {
    atomic_fetch_and_explicit(&s->active, ~(uint32_t)FX_NVM_IO_LOCK_BIT, memory_order_release);
}
static void bump_write_epoch_locked(FxNvmVirtualStore *s) {
    atomic_fetch_add_explicit(&s->active, FX_NVM_EPOCH_INC, memory_order_release);
}
static void mark_dropped_write(FxNvmVirtualStore *s) {
    lock_enter(s);
    atomic_fetch_or_explicit(&s->active, FX_NVM_DROPPED_WRITE_BIT, memory_order_release);
    bump_write_epoch_locked(s);
    atomic_store_explicit(&s->cleared_state, 0u, memory_order_release);
    atomic_store_explicit(&s->card_healthy, 0u, memory_order_release);
    lock_leave(s);
}

static uint32_t crc32_update(uint32_t crc, const uint8_t *data, uint32_t len) {
    for (uint32_t i = 0u; i < len; ++i) {
        crc ^= data[i];
        for (uint32_t b = 0u; b < 8u; ++b)
            crc = (crc >> 1u) ^ (UINT32_C(0xedb88320) & (0u - (crc & 1u)));
    }
    return crc;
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

static int valid_tag6(const char tag6[7]) {
    if (!tag6) return 0;
    for (uint32_t i = 0u; i < 6u; ++i) {
        char c = tag6[i];
        int ok = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'F') || (c >= 'a' && c <= 'f');
        if (!ok) return 0;
    }
    return tag6[6] == '\0';
}

static void build_dir_path(char drive, const char tag6[7], int with_tag, char out[64]) {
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
    if (!out || drive < 'A' || drive > 'Z' || !valid_tag6(tag6) ||
        block_id == 0u || block_id > 0xffffu || slot > 1u)
        return 0;
    build_dir_path(drive, tag6, 1, out);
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

static int find_slot_locked(const FxNvmVirtualStore *s, uint32_t block_id) {
    for (uint32_t i = 0u; i < s->slot_count; ++i)
        if (s->slots[i].block_id == block_id) return (int)i;
    return -1;
}

static FxResult read_exact(const FxNvmVirtualIO *io, int32_t fd, void *dst, uint32_t bytes) {
    uint32_t done = 0u;
    uint32_t calls = 0u;
    while (done < bytes) {
        if (++calls > 65536u) return FX_IO;
        uint32_t got = 0u;
        uint32_t err = io->read(fd, (uint8_t *)dst + done, bytes - done, &got);
        if (err) return FX_IO;
        if (!got || got > bytes - done) return FX_INTEGRITY;
        done += got;
    }
    return FX_OK;
}

static FxResult write_exact(const FxNvmVirtualIO *io, int32_t fd, const void *src, uint32_t bytes) {
    uint32_t done = 0u;
    uint32_t calls = 0u;
    while (done < bytes) {
        if (++calls > 65536u) return FX_IO;
        uint32_t put = 0u;
        uint32_t err = io->write(fd, (const uint8_t *)src + done, bytes - done, &put, NULL);
        if (err || !put || put > bytes - done) return FX_IO;
        done += put;
    }
    return FX_OK;
}

static int try_load_slot_file(const FxNvmVirtualIO *io, uint32_t block_id, uint32_t expected_bytes,
                              uint32_t slot_idx, FxNvmRecordHeader *hdr_out,
                              uint8_t **data_out, uint32_t *cap_out) {
    char path[64];
    if (!fx_nvm_virtual_path(io->drive, io->tag6, block_id, slot_idx, path)) return FX_NVM_LOAD_MISSING;
    int32_t fd = io->open(path, 0u, 0u);
    if (fd < 0)
        return ((uint32_t)fd == UINT32_C(0x80000010)) ? FX_NVM_LOAD_MISSING : FX_NVM_LOAD_UNCERTAIN;
    FxNvmRecordHeader hdr;
    FxResult r = read_exact(io, fd, &hdr, (uint32_t)sizeof(hdr));
    uint8_t *buf = NULL;
    uint32_t alloc_sz = 0u;
    if (r == FX_OK) {
        int is_erased = (hdr.flags & FX_NVM_VIRTUAL_FLAG_ERASED) != 0u;
        if (memcmp(hdr.magic, FX_NVM_VIRTUAL_MAGIC, 4u) != 0 ||
            hdr.version != FX_NVM_VIRTUAL_VERSION ||
            hdr.header_bytes != FX_NVM_VIRTUAL_HEADER_BYTES ||
            (hdr.flags & ~FX_NVM_VIRTUAL_FLAG_ERASED) != 0u ||
            hdr.reserved != 0u ||
            hdr.generation == 0u ||
            hdr.block_id != block_id ||
            memcmp(hdr.target_sha256, io->target_sha256, 32u) != 0 ||
            hdr.payload_bytes > FX_NVM_VIRTUAL_MAX_BLOCK_BYTES ||
            (is_erased && hdr.payload_bytes != 0u) ||
            (!is_erased && (!hdr.payload_bytes || (expected_bytes && hdr.payload_bytes != expected_bytes)))) {
            r = FX_INTEGRITY;
        }
    }
    if (r == FX_OK && hdr.payload_bytes) {
        alloc_sz = hdr.payload_bytes;
        buf = io->allocate(alloc_sz, 0u);
        if (!buf) r = FX_BUDGET;
        else r = read_exact(io, fd, buf, hdr.payload_bytes);
    }
    if (r == FX_OK) {
        /* Reject trailing garbage bytes; distinguish read I/O fault from extra bytes. */
        uint8_t extra = 0u; uint32_t got = 0u;
        uint32_t err = io->read(fd, &extra, 1u, &got);
        if (err) r = FX_IO;
        else if (got) r = FX_INTEGRITY;
    }
    uint32_t cl = io->close(fd);
    if (cl) r = FX_CLOSE;
    if (r == FX_OK) {
        uint32_t want_crc = fx_nvm_virtual_crc32(&hdr, buf, hdr.payload_bytes);
        if (hdr.crc32 != want_crc) r = FX_INTEGRITY;
    }
    if (r != FX_OK) {
        if (buf && io->release) io->release(buf);
        return (r == FX_INTEGRITY) ? FX_NVM_LOAD_CORRUPT : FX_NVM_LOAD_UNCERTAIN;
    }
    *hdr_out = hdr;
    *data_out = buf;
    *cap_out = alloc_sz;
    return FX_NVM_LOAD_VALID;
}

FxResult fx_nvm_virtual_activate(FxNvmVirtualStore *store, const FxNvmVirtualIO *io,
                                 const FxNvmReplaySpec *specs, uint32_t spec_count) {
    if (!store || !io || !io->allocate || !io->release || !io->open || !io->read ||
        !io->write || !io->close || io->drive < 'A' || io->drive > 'Z' || !valid_tag6(io->tag6))
        return FX_ARGUMENT;
    if (spec_count > FX_NVM_VIRTUAL_MAX_BLOCKS) return FX_BOUNDS;
    uint32_t expected = 0u;
    if (!atomic_compare_exchange_strong_explicit(&store->active, &expected, FX_NVM_INIT_BIT,
            memory_order_acq_rel, memory_order_acquire))
        return (expected & FX_NVM_ACTIVE_BIT) ? FX_OK : FX_BUSY;

    lock_enter(store);
    store->io = *io;
    store->slot_count = 0u;
    atomic_store_explicit(&store->dirty_count, 0u, memory_order_relaxed);
    atomic_store_explicit(&store->write_errors, 0u, memory_order_relaxed);
    atomic_store_explicit(&store->cleared_state, 0u, memory_order_relaxed);
    atomic_store_explicit(&store->card_healthy, 0u, memory_order_relaxed);
    lock_leave(store);

    /* Ensure <drive>:\FENESTRA\NVM and <drive>:\FENESTRA\NVM\<TAG6> exist and are writable (H-02). */
    int dir_ok = 1;
    if (io->mkdir) {
        char d1[64], d2[64];
        build_dir_path(io->drive, io->tag6, 0, d1);
        build_dir_path(io->drive, io->tag6, 1, d2);
        (void)io->mkdir(d1);
        uint32_t m2 = io->mkdir(d2);
        if (m2 != 0u) {
            /* Probe writability directly instead of assuming an unverified EEXIST code. */
            char probe[64];
            uint32_t pos = 0u;
            while (d2[pos] && pos + 9u < sizeof(probe)) { probe[pos] = d2[pos]; ++pos; }
            static const char leaf[] = "\\FXCHK.0";
            for (uint32_t i = 0u; leaf[i]; ++i) probe[pos++] = leaf[i];
            probe[pos] = '\0';
            int32_t pfd = io->open(probe, 0x301u, 0u);
            if (pfd < 0) {
                dir_ok = 0;
            } else {
                uint32_t pcl = io->close(pfd);
                uint32_t pur = io->unlink ? io->unlink(probe) : 0u;
                if (pcl != 0u || pur != 0u) dir_ok = 0;
            }
        }
    }

    for (uint32_t i = 0u; i < spec_count; ++i) {
        const FxNvmReplaySpec *sp = &specs[i];
        if (!sp->block_id || sp->bytes > FX_NVM_VIRTUAL_MAX_BLOCK_BYTES) continue;
        FxNvmRecordHeader h[2];
        uint8_t *d[2] = {NULL, NULL};
        uint32_t cap[2] = {0u, 0u};
        int st0 = try_load_slot_file(io, sp->block_id, sp->bytes, 0u, &h[0], &d[0], &cap[0]);
        int st1 = try_load_slot_file(io, sp->block_id, sp->bytes, 1u, &h[1], &d[1], &cap[1]);
        if (st0 == FX_NVM_LOAD_UNCERTAIN || st1 == FX_NVM_LOAD_UNCERTAIN) {
            /* Transient I/O, close, or alloc uncertainty on either slot: never replay
             * a potentially stale sibling slot or allow subsequent flushes to overwrite
             * an intact newer on-card record until explicitly cleared (R17-01 / R343). */
            if (d[0]) { io->release(d[0]); d[0] = NULL; }
            if (d[1]) { io->release(d[1]); d[1] = NULL; }
            dir_ok = 0;
            lock_enter(store);
            int uidx = find_slot_locked(store, sp->block_id);
            if (uidx < 0 && store->slot_count < FX_NVM_VIRTUAL_MAX_BLOCKS) {
                uidx = (int)store->slot_count++;
                memset(&store->slots[uidx], 0, sizeof(store->slots[uidx]));
                store->slots[uidx].block_id = sp->block_id;
            }
            if (uidx >= 0) {
                store->slots[uidx].replayed |= FX_NVM_SLOT_UNCERTAIN_BIT;
            } else {
                atomic_fetch_or_explicit(&store->active, FX_NVM_DROPPED_WRITE_BIT, memory_order_release);
            }
            lock_leave(store);
            continue;
        }
        int ok0 = (st0 == FX_NVM_LOAD_VALID);
        int ok1 = (st1 == FX_NVM_LOAD_VALID);
        int pick = -1;
        if (ok0 && ok1) pick = (h[1].generation > h[0].generation) ? 1 : 0;
        else if (ok0) pick = 0;
        else if (ok1) pick = 1;
        if (pick < 0) continue;
        int other = pick ^ 1;
        if (d[other]) { io->release(d[other]); d[other] = NULL; }

        int is_erased = (h[pick].flags & FX_NVM_VIRTUAL_FLAG_ERASED) != 0u;
        uint32_t replayed = 0u;
        if (!is_erased && sp->ram_addr && sp->bytes && h[pick].payload_bytes == sp->bytes && d[pick]) {
            if (!io->ram_writable || io->ram_writable(sp->ram_addr, sp->bytes)) {
                memcpy((void *)sp->ram_addr, d[pick], sp->bytes);
                nvm_dmb();
                replayed = 1u;
            }
        }
        lock_enter(store);
        int idx = find_slot_locked(store, sp->block_id);
        if (idx < 0 && store->slot_count < FX_NVM_VIRTUAL_MAX_BLOCKS) {
            idx = (int)store->slot_count++;
            memset(&store->slots[idx], 0, sizeof(store->slots[idx]));
            store->slots[idx].block_id = sp->block_id;
        }
        if (idx >= 0) {
            FxNvmShadowSlot *sl = &store->slots[idx];
            /* Never overwrite a newer dirty slot or drop dirty_count during replay (H-02). */
            if (!sl->dirty && (!sl->valid || h[pick].generation > sl->generation)) {
                uint8_t *old_buf = sl->data;
                sl->data = d[pick];
                sl->capacity = cap[pick];
                sl->bytes = h[pick].payload_bytes;
                sl->active_slot = (uint32_t)pick;
                sl->valid = 1u;
                sl->erased = (uint32_t)is_erased;
                sl->dirty = 0u;
                sl->replayed = (sl->replayed & FX_NVM_SLOT_UNCERTAIN_BIT) | replayed;
                sl->generation = h[pick].generation;
                d[pick] = NULL;
                lock_leave(store);
                if (old_buf) io->release(old_buf);
            } else {
                lock_leave(store);
            }
        } else {
            lock_leave(store);
        }
        if (d[pick]) io->release(d[pick]);
    }

    /* Publish io, replayed slots, and card_healthy BEFORE setting ACTIVE_BIT so
     * concurrent writers/readers never observe partially initialized state (H-02). */
    atomic_store_explicit(&store->card_healthy, dir_ok ? 1u : 0u, memory_order_release);
    nvm_dmb();
    for (;;) {
        uint32_t cur = atomic_load_explicit(&store->active, memory_order_acquire);
        uint32_t next = (cur & ~FX_NVM_INIT_BIT) | FX_NVM_ACTIVE_BIT;
        if (atomic_compare_exchange_weak_explicit(&store->active, &cur, next,
                memory_order_acq_rel, memory_order_relaxed))
            break;
    }
    return FX_OK;
}

int fx_nvm_virtual_write(FxNvmVirtualStore *store, uint32_t block_id, const void *src, uint32_t bytes) {
    if (!store || !block_id || !src || !bytes || bytes > FX_NVM_VIRTUAL_MAX_BLOCK_BYTES)
        return 0;
    if (!store_is_active(store)) return 0;

    /* Allocate OUTSIDE spinlock; retry once if concurrent clear() freed slot before re-lock. */
    uint8_t *fresh_buf = NULL;
    uint8_t *old_buf = NULL;
    int stored = 0;
    for (uint32_t attempt = 0u; attempt < 2u && !stored; ++attempt) {
        uint32_t need_alloc = 0u;
        lock_enter(store);
        int idx = find_slot_locked(store, block_id);
        if (idx < 0 || store->slots[idx].capacity < bytes) need_alloc = 1u;
        lock_leave(store);

        if (need_alloc && !fresh_buf) {
            if (!store->io.allocate) {
                mark_dropped_write(store);
                return 0;
            }
            fresh_buf = store->io.allocate(bytes, 0u);
            if (!fresh_buf) {
                mark_dropped_write(store);
                return 0;
            }
        }

        uint64_t now = store->io.now_ms ? store->io.now_ms() : 0u;
        lock_enter(store);
        idx = find_slot_locked(store, block_id);
        if (idx < 0) {
            if (store->slot_count < FX_NVM_VIRTUAL_MAX_BLOCKS) {
                idx = (int)store->slot_count++;
                memset(&store->slots[idx], 0, sizeof(store->slots[idx]));
                store->slots[idx].block_id = block_id;
            }
        }
        if (idx >= 0) {
            FxNvmShadowSlot *sl = &store->slots[idx];
            if (sl->capacity < bytes) {
                if (!fresh_buf) {
                    lock_leave(store);
                    continue;
                }
                old_buf = sl->data;
                sl->data = fresh_buf;
                sl->capacity = bytes;
                fresh_buf = NULL;
            }
            if (sl->data && sl->capacity >= bytes) {
                memcpy(sl->data, src, bytes);
                sl->bytes = bytes;
                sl->valid = 1u;
                sl->erased = 0u;
                ++sl->generation;
                if (!sl->dirty) {
                    sl->dirty = 1u;
                    sl->dirty_since_ms = now;
                    atomic_fetch_add_explicit(&store->dirty_count, 1u, memory_order_release);
                }
                atomic_store_explicit(&store->cleared_state, 0u, memory_order_release);
                bump_write_epoch_locked(store);
                stored = 1;
            }
        }
        lock_leave(store);
        if (idx < 0) break;
    }

    if (fresh_buf && store->io.release) store->io.release(fresh_buf);
    if (old_buf && store->io.release) store->io.release(old_buf);
    if (!stored) mark_dropped_write(store);
    return stored;
}

int fx_nvm_virtual_erase(FxNvmVirtualStore *store, uint32_t block_id) {
    if (!store || !block_id) return 0;
    if (!store_is_active(store)) return 0;
    uint64_t now = store->io.now_ms ? store->io.now_ms() : 0u;
    int stored = 0;
    lock_enter(store);
    int idx = find_slot_locked(store, block_id);
    if (idx < 0 && store->slot_count < FX_NVM_VIRTUAL_MAX_BLOCKS) {
        idx = (int)store->slot_count++;
        memset(&store->slots[idx], 0, sizeof(store->slots[idx]));
        store->slots[idx].block_id = block_id;
    }
    if (idx >= 0) {
        FxNvmShadowSlot *sl = &store->slots[idx];
        sl->bytes = 0u;
        sl->valid = 1u;
        sl->erased = 1u;
        ++sl->generation;
        if (!sl->dirty) {
            sl->dirty = 1u;
            sl->dirty_since_ms = now;
            atomic_fetch_add_explicit(&store->dirty_count, 1u, memory_order_release);
        }
        atomic_store_explicit(&store->cleared_state, 0u, memory_order_release);
        bump_write_epoch_locked(store);
        stored = 1;
    }
    lock_leave(store);
    if (!stored) mark_dropped_write(store);
    return stored;
}

int fx_nvm_virtual_is_erased(FxNvmVirtualStore *store, uint32_t block_id) {
    if (!store || !block_id || !store_is_active(store)) return 0;
    int erased = 0;
    lock_enter(store);
    int idx = find_slot_locked(store, block_id);
    if (idx >= 0 && store->slots[idx].valid && store->slots[idx].erased) erased = 1;
    lock_leave(store);
    return erased;
}

int fx_nvm_virtual_read(FxNvmVirtualStore *store, uint32_t block_id, void *dst, uint32_t bytes) {
    if (!store || !block_id || !dst || !bytes || !store_is_active(store))
        return 0;
    int hit = 0;
    lock_enter(store);
    int idx = find_slot_locked(store, block_id);
    if (idx >= 0) {
        const FxNvmShadowSlot *sl = &store->slots[idx];
        if (sl->valid && !sl->erased && sl->data && sl->bytes == bytes) {
            memcpy(dst, sl->data, bytes);
            hit = 1;
        }
    }
    lock_leave(store);
    return hit;
}

static FxResult flush_one_slot(FxNvmVirtualStore *store, uint32_t index, uint64_t now_ms, int force_all, uint32_t *did_flush) {
    uint32_t block_id = 0u, bytes = 0u, erased = 0u, next_slot = 0u;
    uint64_t gen = 0u;
    int should_flush = 0;
    if (did_flush) *did_flush = 0u;

    int uncertain_slot = 0;
    lock_enter(store);
    if (index < store->slot_count) {
        const FxNvmShadowSlot *sl = &store->slots[index];
        if (sl->valid && sl->dirty) {
            if (sl->replayed & FX_NVM_SLOT_UNCERTAIN_BIT) {
                uncertain_slot = 1;
            } else {
                uint64_t age = (now_ms >= sl->dirty_since_ms) ? (now_ms - sl->dirty_since_ms) : FX_NVM_VIRTUAL_DEBOUNCE_MS;
                if (force_all || age >= FX_NVM_VIRTUAL_DEBOUNCE_MS) {
                    should_flush = 1;
                    block_id = sl->block_id;
                    bytes = sl->erased ? 0u : sl->bytes;
                    erased = sl->erased;
                    gen = sl->generation;
                    next_slot = sl->active_slot ^ 1u;
                }
            }
        }
    }
    lock_leave(store);
    if (uncertain_slot) {
        atomic_store_explicit(&store->card_healthy, 0u, memory_order_release);
        atomic_fetch_add_explicit(&store->write_errors, 1u, memory_order_relaxed);
        return FX_IO;
    }
    if (!should_flush) return FX_OK;

    /* Allocate snapshot buffer OUTSIDE spinlock so card I/O never holds store->lock. */
    uint8_t *snap = NULL;
    uint32_t snap_cap = bytes;
    if (snap_cap) {
        snap = store->io.allocate(snap_cap, 0u);
        if (!snap) {
            atomic_store_explicit(&store->card_healthy, 0u, memory_order_release);
            atomic_fetch_add_explicit(&store->write_errors, 1u, memory_order_relaxed);
            return FX_BUDGET;
        }
    }

    lock_enter(store);
    int ready = 0;
    if (index < store->slot_count && store->slots[index].block_id == block_id && store->slots[index].dirty) {
        const FxNvmShadowSlot *sl = &store->slots[index];
        erased = sl->erased;
        bytes = erased ? 0u : sl->bytes;
        gen = sl->generation;
        next_slot = sl->active_slot ^ 1u;
        if (!bytes) {
            ready = 1;
        } else if (bytes <= snap_cap && sl->data) {
            memcpy(snap, sl->data, bytes);
            ready = 1;
        }
    }
    lock_leave(store);

    if (!ready) {
        if (snap && store->io.release) store->io.release(snap);
        return FX_BUSY;
    }

    char path[64];
    if (!fx_nvm_virtual_path(store->io.drive, store->io.tag6, block_id, next_slot, path)) {
        if (snap && store->io.release) store->io.release(snap);
        return FX_ARGUMENT;
    }
    FxNvmRecordHeader hdr;
    memset(&hdr, 0, sizeof(hdr));
    memcpy(hdr.magic, FX_NVM_VIRTUAL_MAGIC, 4u);
    hdr.version = FX_NVM_VIRTUAL_VERSION;
    hdr.header_bytes = FX_NVM_VIRTUAL_HEADER_BYTES;
    hdr.flags = erased ? FX_NVM_VIRTUAL_FLAG_ERASED : 0u;
    memcpy(hdr.target_sha256, store->io.target_sha256, 32u);
    hdr.generation = gen;
    hdr.block_id = block_id;
    hdr.payload_bytes = bytes;
    hdr.crc32 = fx_nvm_virtual_crc32(&hdr, snap, bytes);
    hdr.reserved = 0u;

    /* 0x301 = O_WRONLY | O_CREAT | O_TRUNC (verified Nikon PrFILE2 flags). */
    int32_t fd = store->io.open(path, 0x301u, 0u);
    FxResult r = (fd < 0) ? FX_IO : FX_OK;
    if (r == FX_OK) r = write_exact(&store->io, fd, &hdr, (uint32_t)sizeof(hdr));
    if (r == FX_OK && bytes) r = write_exact(&store->io, fd, snap, bytes);
    if (fd >= 0) {
        uint32_t cl = store->io.close(fd);
        if (cl && r == FX_OK) r = FX_CLOSE;
    }
    if (snap && store->io.release) store->io.release(snap);

    if (r != FX_OK) {
        atomic_store_explicit(&store->card_healthy, 0u, memory_order_release);
        atomic_fetch_add_explicit(&store->write_errors, 1u, memory_order_relaxed);
        return r;
    }

    lock_enter(store);
    if (index < store->slot_count && store->slots[index].block_id == block_id) {
        FxNvmShadowSlot *sl = &store->slots[index];
        sl->active_slot = next_slot;
        /* Only clear dirty if no newer concurrent DataService write arrived during card I/O! */
        if (sl->dirty && sl->generation == gen) {
            sl->dirty = 0u;
            uint32_t cur = atomic_load_explicit(&store->dirty_count, memory_order_relaxed);
            if (cur) atomic_fetch_sub_explicit(&store->dirty_count, 1u, memory_order_release);
        }
    }
    lock_leave(store);

    atomic_fetch_add_explicit(&store->flush_count, 1u, memory_order_relaxed);
    if (did_flush) *did_flush = 1u;
    return FX_OK;
}

FxResult fx_nvm_virtual_poll_flush(FxNvmVirtualStore *store, uint64_t now_ms, int force_all) {
    if (!store || !store_is_active(store)) return FX_OK;
    if (!io_lock_try_acquire(store))
        return store_is_active(store) ? FX_BUSY : FX_OK;
    FxResult first_err = FX_OK;
    if (!atomic_load_explicit(&store->dirty_count, memory_order_acquire)) goto done;
    if (!store->io.open || !store->io.write || !store->io.close || !store->io.allocate) {
        first_err = FX_CAPABILITY;
        goto done;
    }
    uint32_t max_passes = force_all ? 16u : 1u;
    uint32_t total_flushed = 0u;
    for (uint32_t pass = 0u; pass < max_passes; ++pass) {
        if (!atomic_load_explicit(&store->dirty_count, memory_order_acquire)) break;
        lock_enter(store);
        uint32_t count = store->slot_count;
        lock_leave(store);
        uint32_t flushed_any = 0u;
        for (uint32_t i = 0u; i < count; ++i) {
            uint32_t did = 0u;
            FxResult r = flush_one_slot(store, i, now_ms, force_all, &did);
            if (did) { flushed_any = 1u; total_flushed = 1u; }
            else if (r != FX_OK && r != FX_BUSY && first_err == FX_OK) first_err = r;
        }
        if (first_err != FX_OK && !flushed_any) break;
    }
    if (force_all && first_err == FX_OK &&
        atomic_load_explicit(&store->dirty_count, memory_order_acquire) != 0u)
        first_err = FX_BUSY;
    /* R42: Auto-recover VOLATILE -> VIRTUAL once a clean flush persists every
     * dirty block and neither a dropped RAM write nor an uncertain boot slot exists. */
    if (first_err == FX_OK && total_flushed) {
        lock_enter(store);
        uint32_t act = atomic_load_explicit(&store->active, memory_order_acquire);
        int any_uncertain = 0;
        for (uint32_t i = 0u; i < store->slot_count; ++i) {
            if (store->slots[i].replayed & FX_NVM_SLOT_UNCERTAIN_BIT) {
                any_uncertain = 1;
                break;
            }
        }
        if (!any_uncertain && !(act & FX_NVM_DROPPED_WRITE_BIT) &&
            atomic_load_explicit(&store->dirty_count, memory_order_acquire) == 0u) {
            atomic_store_explicit(&store->card_healthy, 1u, memory_order_release);
        }
        lock_leave(store);
    }
done:
    io_lock_release(store);
    return first_err;
}

FxResult fx_nvm_virtual_clear(FxNvmVirtualStore *store, const FxNvmReplaySpec *specs, uint32_t spec_count) {
    if (!store || !store_is_active(store)) return FX_STATE;
    if (!io_lock_try_acquire(store))
        return store_is_active(store) ? FX_BUSY : FX_STATE;
    /* Collect block IDs to unlink and clear RAM payloads while preserving monotonic
     * slot generation counters so a failed unlink or future write cannot resurrect
     * older on-card records (H-02). */
    uint32_t ids[FX_NVM_VIRTUAL_MAX_BLOCKS * 2u];
    uint32_t id_count = 0u;
    uint8_t *to_free[FX_NVM_VIRTUAL_MAX_BLOCKS];
    uint32_t free_count = 0u;

    lock_enter(store);
    uint32_t active_before = atomic_fetch_and_explicit(&store->active, ~(uint32_t)FX_NVM_DROPPED_WRITE_BIT,
                                                       memory_order_acq_rel);
    uint32_t had_dropped = active_before & FX_NVM_DROPPED_WRITE_BIT;
    uint32_t epoch_before = active_before >> 4u;
    for (uint32_t i = 0u; i < store->slot_count; ++i) {
        FxNvmShadowSlot *sl = &store->slots[i];
        if (sl->block_id && id_count < FX_NVM_VIRTUAL_MAX_BLOCKS * 2u)
            ids[id_count++] = sl->block_id;
        if (sl->data && free_count < FX_NVM_VIRTUAL_MAX_BLOCKS)
            to_free[free_count++] = sl->data;
        sl->data = NULL;
        sl->capacity = sl->bytes = sl->valid = sl->erased = sl->dirty = 0u;
        sl->replayed &= FX_NVM_SLOT_UNCERTAIN_BIT;
    }
    atomic_store_explicit(&store->dirty_count, 0u, memory_order_release);
    lock_leave(store);

    for (uint32_t i = 0u; i < free_count; ++i)
        if (store->io.release) store->io.release(to_free[i]);

    for (uint32_t i = 0u; i < spec_count; ++i) {
        uint32_t bid = specs[i].block_id;
        if (!bid) continue;
        int seen = 0;
        for (uint32_t j = 0u; j < id_count; ++j)
            if (ids[j] == bid) { seen = 1; break; }
        if (!seen && id_count < FX_NVM_VIRTUAL_MAX_BLOCKS * 2u)
            ids[id_count++] = bid;
    }

    int unlink_failed = store->io.unlink ? 0 : 1;
    if (store->io.unlink) {
        for (uint32_t i = 0u; i < id_count; ++i) {
            for (uint32_t slot = 0u; slot < 2u; ++slot) {
                char path[64];
                if (!fx_nvm_virtual_path(store->io.drive, store->io.tag6, ids[i], slot, path))
                    continue;
                int exists = 1;
                if (store->io.open && store->io.close) {
                    int32_t fd = store->io.open(path, 0u, 0u);
                    if (fd < 0) {
                        if ((uint32_t)fd == UINT32_C(0x80000010)) exists = 0;
                        else { unlink_failed = 1; exists = 0; }
                    } else {
                        if (store->io.close(fd) != 0u) unlink_failed = 1;
                    }
                }
                if (exists) {
                    uint32_t ur = store->io.unlink(path);
                    if (ur != 0u && ur != UINT32_C(0x80000010))
                        unlink_failed = 1;
                }
            }
        }
    }
    lock_enter(store);
    uint32_t active_after = atomic_load_explicit(&store->active, memory_order_acquire);
    uint32_t epoch_after = active_after >> 4u;
    if (unlink_failed) {
        if (had_dropped)
            atomic_fetch_or_explicit(&store->active, FX_NVM_DROPPED_WRITE_BIT, memory_order_release);
        atomic_store_explicit(&store->cleared_state, 0u, memory_order_release);
        atomic_store_explicit(&store->card_healthy, 0u, memory_order_release);
        atomic_fetch_add_explicit(&store->write_errors, 1u, memory_order_relaxed);
    } else {
        for (uint32_t i = 0u; i < store->slot_count; ++i)
            store->slots[i].replayed &= ~(uint32_t)FX_NVM_SLOT_UNCERTAIN_BIT;
        if (!(active_after & FX_NVM_DROPPED_WRITE_BIT)) {
            atomic_store_explicit(&store->card_healthy, 1u, memory_order_release);
            if (epoch_after == epoch_before)
                atomic_store_explicit(&store->cleared_state, 1u, memory_order_release);
        }
    }
    lock_leave(store);
    io_lock_release(store);
    return unlink_failed ? FX_IO : FX_OK;
}

uint32_t fx_nvm_virtual_status(const FxNvmVirtualStore *store, int guard_active, int clearing) {
    if (!guard_active) return FX_NVM_STATUS_NORMAL;
    if (clearing) return FX_NVM_STATUS_CLEARING;
    if (!store || !store_is_active(store))
        return FX_NVM_STATUS_VOLATILE;
    if (!atomic_load_explicit(&store->card_healthy, memory_order_acquire))
        return FX_NVM_STATUS_VOLATILE;
    if (atomic_load_explicit(&store->cleared_state, memory_order_acquire))
        return FX_NVM_STATUS_CLEARED;
    return FX_NVM_STATUS_VIRTUAL;
}
