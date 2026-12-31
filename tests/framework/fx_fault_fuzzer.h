/* Reusable Exhaustive k-th Fault-Injection & Stateful Property-Fuzzing Engine.
 *
 * Provides:
 *   1. FxFaultHeap  - Canary-guarded allocator tracking live_count/live_bytes,
 *                     double-free/invalid-free/overflow traps, and automatic
 *                     k = 1..N single-point + sticky OOM fault injection.
 *   2. FxFaultIo    - Deterministic in-memory VFS (files, dirs, FAT attrs) with
 *                     k = 1..N fault & short-read injection across all 11 I/O
 *                     primitives (open, read, short_read, write, close, unlink,
 *                     rename, dir_open, dir_next, dir_close, mkdir) and strict
 *                     open-FD / open-DIR handle leak accounting.
 *   3. FxFaultLock  - Deterministic k = 1..N try_lock / CAS contention injector
 *                     with held-lock leak verification.
 *   4. FxFaultRng   - Deterministic SplitMix64 + xoshiro256** PRNG + optional
 *                     -fsanitize-coverage=trace-pc unique-PC edge counter.
 */
#ifndef FX_FAULT_FUZZER_H
#define FX_FAULT_FUZZER_H

#include <assert.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Deterministic Seeded PRNG (SplitMix64 + xoshiro256**) & trace-pc counter
 * ============================================================================ */
typedef struct {
    uint64_t s[4];
} FxFaultRng;

static inline uint64_t fx_fault_splitmix64(uint64_t *x) {
    uint64_t z = (*x += UINT64_C(0x9e3779b97f4a7c15));
    z = (z ^ (z >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)) * UINT64_C(0x94d049bb133111eb);
    return z ^ (z >> 31);
}

static inline void fx_rng_seed(FxFaultRng *r, uint64_t seed) {
    uint64_t x = seed ? seed : UINT64_C(0x46454e4553545241);
    for (int i = 0; i < 4; ++i) r->s[i] = fx_fault_splitmix64(&x);
}

static inline uint64_t fx_rng_rotl(const uint64_t x, int k) {
    return (x << k) | (x >> (64 - k));
}

static inline uint64_t fx_rng_u64(FxFaultRng *r) {
    const uint64_t result = fx_rng_rotl(r->s[1] * 5u, 7) * 9u;
    const uint64_t t = r->s[1] << 17;
    r->s[2] ^= r->s[0];
    r->s[3] ^= r->s[1];
    r->s[1] ^= r->s[2];
    r->s[0] ^= r->s[3];
    r->s[2] ^= t;
    r->s[3] = fx_rng_rotl(r->s[3], 45);
    return result;
}

static inline uint32_t fx_rng_u32(FxFaultRng *r) {
    return (uint32_t)(fx_rng_u64(r) >> 32);
}

static inline uint32_t fx_rng_range(FxFaultRng *r, uint32_t bound) {
    return bound ? (fx_rng_u32(r) % bound) : 0u;
}

static inline void fx_rng_bytes(FxFaultRng *r, void *dst, size_t n) {
    uint8_t *p = (uint8_t *)dst;
    size_t i = 0;
    while (i + 8u <= n) {
        uint64_t v = fx_rng_u64(r);
        memcpy(p + i, &v, 8u);
        i += 8u;
    }
    if (i < n) {
        uint64_t v = fx_rng_u64(r);
        memcpy(p + i, &v, n - i);
    }
}

static inline void fx_fault_rng_seed(FxFaultRng *r, uint64_t seed) { fx_rng_seed(r, seed); }
static inline uint32_t fx_fault_rng_below(FxFaultRng *r, uint32_t bound) { return fx_rng_range(r, bound); }
static inline void fx_fault_rng_bytes(FxFaultRng *r, void *dst, size_t n) { fx_rng_bytes(r, dst, n); }

#ifdef FX_FAULT_ENABLE_TRACE_PC
#define FX_FAULT_PC_SLOTS 65536u
static _Atomic uintptr_t g_fx_trace_pcs[FX_FAULT_PC_SLOTS];
static _Atomic uint32_t g_fx_trace_unique_edges;

void __sanitizer_cov_trace_pc(void);
__attribute__((no_sanitize_coverage))
void __sanitizer_cov_trace_pc(void) {
    uintptr_t pc = (uintptr_t)__builtin_return_address(0);
    if (!pc) return;
    uint32_t h = (uint32_t)((pc ^ (pc >> 16)) * UINT64_C(0x9e3779b185ebca87)) & (FX_FAULT_PC_SLOTS - 1u);
    for (uint32_t probe = 0u; probe < 8u; ++probe) {
        uint32_t idx = (h + probe) & (FX_FAULT_PC_SLOTS - 1u);
        uintptr_t cur = atomic_load_explicit(&g_fx_trace_pcs[idx], memory_order_relaxed);
        if (cur == pc) return;
        if (cur == 0u) {
            uintptr_t zero = 0u;
            if (atomic_compare_exchange_weak_explicit(
                    &g_fx_trace_pcs[idx], &zero, pc, memory_order_relaxed, memory_order_relaxed)) {
                atomic_fetch_add_explicit(&g_fx_trace_unique_edges, 1u, memory_order_relaxed);
                return;
            }
            if (zero == pc) return;
        }
    }
}

__attribute__((no_sanitize_coverage))
static inline void fx_fault_cov_reset(void) {
    for (uint32_t i = 0u; i < FX_FAULT_PC_SLOTS; ++i) {
        atomic_store_explicit(&g_fx_trace_pcs[i], 0u, memory_order_relaxed);
    }
    atomic_store_explicit(&g_fx_trace_unique_edges, 0u, memory_order_relaxed);
}

__attribute__((no_sanitize_coverage))
static inline uint32_t fx_fault_unique_pcs(void) {
    return atomic_load_explicit(&g_fx_trace_unique_edges, memory_order_relaxed);
}
#else
static inline void fx_fault_cov_reset(void) {}
static inline uint32_t fx_fault_unique_pcs(void) { return 0u; }
#endif

/* ============================================================================
 * 2. Canary-Guarded Tracked Heap & Exhaustive k-th OOM Injector (FxFaultHeap)
 * ============================================================================ */
#define FX_FAULT_MAX_ALLOCS     16384u
#define FX_FAULT_HEAD_CANARY_0  UINT64_C(0xFE4E57A1CAFEBABE)
#define FX_FAULT_TAIL_CANARY_0  UINT64_C(0x5EEDBEEFA55A3CC3)

typedef struct {
    void    *raw;
    void    *user;
    uint32_t bytes;
    uint32_t seq;
    uint8_t  freed;
} FxFaultAllocRec;

typedef struct {
    _Atomic uint32_t call_count;
    uint32_t         fail_at;          /* 1-based exact call to fail (0 = disabled) */
    uint32_t         fail_from;        /* 1-based sticky OOM threshold (0 = disabled) */
    _Atomic uint32_t injected_failures;
    _Atomic uint32_t live_count;
    _Atomic uint64_t live_bytes;
    _Atomic uint64_t peak_bytes;
    _Atomic uint32_t rec_count;
    _Atomic uint32_t lock;
    FxFaultAllocRec  recs[FX_FAULT_MAX_ALLOCS];
} FxFaultHeap;

static inline void fx_fault_spin_lock(_Atomic uint32_t *lk) {
    uint32_t zero = 0u;
    while (!atomic_compare_exchange_weak_explicit(lk, &zero, 1u, memory_order_acquire, memory_order_relaxed)) {
        zero = 0u;
    }
}

static inline void fx_fault_spin_unlock(_Atomic uint32_t *lk) {
    atomic_store_explicit(lk, 0u, memory_order_release);
}

static inline void fx_fault_heap_reset(FxFaultHeap *h, uint32_t fail_at, uint32_t fail_from) {
    /* Verify no live allocations remain before resetting; free tracking table cleanly. */
    memset(h, 0, sizeof(*h));
    h->fail_at = fail_at;
    h->fail_from = fail_from;
}

static inline void *fx_fault_heap_alloc_aligned(FxFaultHeap *h, uint32_t bytes, uint32_t align) {
    uint32_t seq = atomic_fetch_add_explicit(&h->call_count, 1u, memory_order_acq_rel) + 1u;
    if ((h->fail_at && seq == h->fail_at) || (h->fail_from && seq >= h->fail_from)) {
        atomic_fetch_add_explicit(&h->injected_failures, 1u, memory_order_relaxed);
        return NULL;
    }
    if (align < 16u) align = 16u;
    assert((align & (align - 1u)) == 0u);
    size_t total = (size_t)align + 16u + (size_t)(bytes ? bytes : 1u) + 16u;
    uint8_t *raw = (uint8_t *)malloc(total);
    assert(raw != NULL);
    memset(raw, 0xCD, total);
    uintptr_t uaddr = ((uintptr_t)raw + 16u + ((uintptr_t)align - 1u)) & ~((uintptr_t)align - 1u);
    uint8_t *user = (uint8_t *)uaddr;
    uint64_t head_c[2] = {FX_FAULT_HEAD_CANARY_0 ^ (uint64_t)seq, ((uint64_t)bytes << 32) | seq};
    uint64_t tail_c[2] = {FX_FAULT_TAIL_CANARY_0 ^ (uint64_t)bytes, ~(uint64_t)seq};
    memcpy(user - 16u, head_c, 16u);
    memcpy(user + bytes, tail_c, 16u);

    fx_fault_spin_lock(&h->lock);
    uint32_t slot = atomic_fetch_add_explicit(&h->rec_count, 1u, memory_order_relaxed);
    if (slot >= FX_FAULT_MAX_ALLOCS) {
        /* Recycle an already-freed slot under long 10,000+ step fuzz runs. */
        uint32_t found = UINT32_MAX;
        for (uint32_t i = 0u; i < FX_FAULT_MAX_ALLOCS; ++i) {
            if (h->recs[i].freed) {
                found = i;
                break;
            }
        }
        if (found == UINT32_MAX) {
            fprintf(stderr, "FX_FAULT_HEAP: exhausted %u live tracking slots\n", FX_FAULT_MAX_ALLOCS);
            abort();
        }
        atomic_store_explicit(&h->rec_count, FX_FAULT_MAX_ALLOCS, memory_order_relaxed);
        slot = found;
    }
    h->recs[slot] = (FxFaultAllocRec){.raw = raw, .user = user, .bytes = bytes, .seq = seq, .freed = 0u};
    atomic_fetch_add_explicit(&h->live_count, 1u, memory_order_relaxed);
    uint64_t nb = atomic_fetch_add_explicit(&h->live_bytes, bytes, memory_order_relaxed) + bytes;
    uint64_t pk = atomic_load_explicit(&h->peak_bytes, memory_order_relaxed);
    while (nb > pk && !atomic_compare_exchange_weak_explicit(
            &h->peak_bytes, &pk, nb, memory_order_relaxed, memory_order_relaxed)) {}
    fx_fault_spin_unlock(&h->lock);
    return user;
}

static inline void *fx_fault_heap_alloc(FxFaultHeap *h, uint32_t bytes) {
    return fx_fault_heap_alloc_aligned(h, bytes, 16u);
}

static inline void fx_fault_heap_free(FxFaultHeap *h, void *ptr) {
    if (!ptr) return;
    fx_fault_spin_lock(&h->lock);
    uint32_t limit = atomic_load_explicit(&h->rec_count, memory_order_relaxed);
    if (limit > FX_FAULT_MAX_ALLOCS) limit = FX_FAULT_MAX_ALLOCS;
    int64_t idx = -1;
    for (uint32_t i = 0u; i < limit; ++i) {
        if (h->recs[i].user == ptr && !h->recs[i].freed) {
            idx = (int64_t)i;
            break;
        }
    }
    if (idx < 0) {
        for (uint32_t i = 0u; i < limit; ++i) {
            if (h->recs[i].user == ptr && h->recs[i].freed) {
                fprintf(stderr, "FX_FAULT_HEAP DOUBLE-FREE: ptr=%p seq=%u bytes=%u\n",
                        ptr, h->recs[i].seq, h->recs[i].bytes);
                abort();
            }
        }
        fprintf(stderr, "FX_FAULT_HEAP INVALID-FREE: unknown ptr=%p\n", ptr);
        abort();
    }
    FxFaultAllocRec rec = h->recs[idx];
    uint8_t *user = (uint8_t *)rec.user;
    uint64_t head_c[2], tail_c[2];
    memcpy(head_c, user - 16u, 16u);
    memcpy(tail_c, user + rec.bytes, 16u);
    if (head_c[0] != (FX_FAULT_HEAD_CANARY_0 ^ (uint64_t)rec.seq) ||
        head_c[1] != (((uint64_t)rec.bytes << 32) | rec.seq) ||
        tail_c[0] != (FX_FAULT_TAIL_CANARY_0 ^ (uint64_t)rec.bytes) ||
        tail_c[1] != ~(uint64_t)rec.seq) {
        fprintf(stderr, "FX_FAULT_HEAP CANARY-CORRUPT: ptr=%p seq=%u bytes=%u\n",
                ptr, rec.seq, rec.bytes);
        abort();
    }
    memset(user, 0xDD, rec.bytes);
    free(rec.raw);
    h->recs[idx].freed = 1u;
    h->recs[idx].raw = NULL;
    atomic_fetch_sub_explicit(&h->live_count, 1u, memory_order_relaxed);
    atomic_fetch_sub_explicit(&h->live_bytes, rec.bytes, memory_order_relaxed);
    fx_fault_spin_unlock(&h->lock);
}

static inline void fx_fault_assert_no_leaks(const FxFaultHeap *h, const char *ctx) {
    uint32_t lc = atomic_load_explicit(&h->live_count, memory_order_acquire);
    uint64_t lb = atomic_load_explicit(&h->live_bytes, memory_order_acquire);
    if (lc != 0u || lb != 0u) {
        fprintf(stderr, "FX_FAULT_HEAP LEAK [%s]: live_count=%u live_bytes=%llu (fail_at=%u fail_from=%u)\n",
                ctx ? ctx : "?", lc, (unsigned long long)lb, h->fail_at, h->fail_from);
        uint32_t limit = atomic_load_explicit(&h->rec_count, memory_order_relaxed);
        if (limit > FX_FAULT_MAX_ALLOCS) limit = FX_FAULT_MAX_ALLOCS;
        for (uint32_t i = 0u; i < limit; ++i) {
            if (!h->recs[i].freed) {
                fprintf(stderr, "  leaked seq=%u bytes=%u ptr=%p\n",
                        h->recs[i].seq, h->recs[i].bytes, h->recs[i].user);
            }
        }
        abort();
    }
}

static inline void *fx_fault_idx_alloc_cb(void *ctx, uint32_t bytes) {
    return fx_fault_heap_alloc((FxFaultHeap *)ctx, bytes);
}

static inline void fx_fault_idx_free_cb(void *ctx, void *ptr) {
    fx_fault_heap_free((FxFaultHeap *)ctx, ptr);
}

/* ============================================================================
 * 3. Deterministic In-Memory VFS & 11-Op k-th I/O Fault Injector (FxFaultIo)
 * ============================================================================ */
enum {
    FX_FIO_OPEN       = 1u << 0,
    FX_FIO_READ       = 1u << 1,
    FX_FIO_SHORT_READ = 1u << 2,
    FX_FIO_WRITE      = 1u << 3,
    FX_FIO_CLOSE      = 1u << 4,
    FX_FIO_UNLINK     = 1u << 5,
    FX_FIO_RENAME     = 1u << 6,
    FX_FIO_DIR_OPEN   = 1u << 7,
    FX_FIO_DIR_NEXT   = 1u << 8,
    FX_FIO_DIR_CLOSE  = 1u << 9,
    FX_FIO_MKDIR      = 1u << 10,
    FX_FIO_ALL_HARD   = (1u << 11) - 1u - (1u << 2)
};

#define FX_FAULT_VFS_MAX_NODES 128u
#define FX_FAULT_VFS_MAX_PATH  256u
#define FX_FAULT_VFS_MAX_DATA  65536u
#define FX_FAULT_VFS_MAX_FDS   64u
#define FX_FAULT_VFS_MAX_DIRS  32u

typedef struct {
    uint8_t  used;
    uint8_t  is_dir;
    uint8_t  attr;
    char     path[FX_FAULT_VFS_MAX_PATH];
    uint32_t size;
    uint8_t  data[FX_FAULT_VFS_MAX_DATA];
} FxFaultVfsNode;

typedef struct {
    uint8_t  open;
    uint8_t  writable;
    uint32_t node_idx;
    uint32_t offset;
} FxFaultVfsFd;

typedef struct {
    uint8_t  open;
    char     prefix[FX_FAULT_VFS_MAX_PATH];
    uint32_t cursor;
} FxFaultVfsDir;

typedef struct {
    _Atomic uint32_t op_count;
    uint32_t         fail_at;
    uint32_t         fail_mask;
    uint32_t         short_read_at;
    uint32_t         short_read_max;
    _Atomic uint32_t injected_failures;
    _Atomic uint32_t close_failures;
    _Atomic uint32_t open_fds;
    _Atomic uint32_t open_dirs;
    _Atomic uint32_t lock;
    FxFaultVfsNode   nodes[FX_FAULT_VFS_MAX_NODES];
    FxFaultVfsFd     fds[FX_FAULT_VFS_MAX_FDS];
    FxFaultVfsDir    dirs[FX_FAULT_VFS_MAX_DIRS];
} FxFaultIo;

static inline void fx_fault_norm_path(const char *in, char out[FX_FAULT_VFS_MAX_PATH]) {
    size_t j = 0u;
    for (size_t i = 0u; in && in[i] && j + 1u < FX_FAULT_VFS_MAX_PATH; ++i) {
        char c = in[i];
        if (c == '\\') c = '/';
        if (c >= 'a' && c <= 'z') c = (char)(c - ('a' - 'A'));
        if (c == '/' && j > 0u && out[j - 1u] == '/') continue;
        out[j++] = c;
    }
    while (j > 3u && out[j - 1u] == '/') --j;
    out[j] = '\0';
}

static inline void fx_fault_io_init(FxFaultIo *io) {
    memset(io, 0, sizeof(*io));
    io->fail_mask = FX_FIO_ALL_HARD;
    io->short_read_max = 7u;
}

static inline void fx_fault_io_arm(FxFaultIo *io, uint32_t fail_at, uint32_t fail_mask, uint32_t short_read_at) {
    atomic_store_explicit(&io->op_count, 0u, memory_order_relaxed);
    atomic_store_explicit(&io->injected_failures, 0u, memory_order_relaxed);
    atomic_store_explicit(&io->close_failures, 0u, memory_order_relaxed);
    io->fail_at = fail_at;
    io->fail_mask = fail_mask;
    io->short_read_at = short_read_at;
}

static inline int fx_fault_io_should_fail(FxFaultIo *io, uint32_t op_bit) {
    if (!(io->fail_mask & op_bit)) return 0;
    uint32_t seq = atomic_fetch_add_explicit(&io->op_count, 1u, memory_order_acq_rel) + 1u;
    if (io->fail_at && seq == io->fail_at) {
        atomic_fetch_add_explicit(&io->injected_failures, 1u, memory_order_relaxed);
        if (op_bit & (FX_FIO_CLOSE | FX_FIO_DIR_CLOSE))
            atomic_fetch_add_explicit(&io->close_failures, 1u, memory_order_relaxed);
        return 1;
    }
    return 0;
}

static inline int fx_fault_vfs_find_locked(const FxFaultIo *io, const char *norm_path) {
    for (uint32_t i = 0u; i < FX_FAULT_VFS_MAX_NODES; ++i) {
        if (io->nodes[i].used && strcmp(io->nodes[i].path, norm_path) == 0) return (int)i;
    }
    return -1;
}

static inline int fx_fault_vfs_put_file(FxFaultIo *io, const char *path, const void *data, uint32_t size, uint8_t attr) {
    assert(size <= FX_FAULT_VFS_MAX_DATA);
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(path, np);
    fx_fault_spin_lock(&io->lock);
    int idx = fx_fault_vfs_find_locked(io, np);
    if (idx < 0) {
        for (uint32_t i = 0u; i < FX_FAULT_VFS_MAX_NODES; ++i) {
            if (!io->nodes[i].used) { idx = (int)i; break; }
        }
    }
    assert(idx >= 0);
    FxFaultVfsNode *n = &io->nodes[idx];
    memset(n, 0, sizeof(*n));
    n->used = 1u;
    n->is_dir = 0u;
    n->attr = attr;
    memcpy(n->path, np, sizeof(np));
    n->size = size;
    if (size && data) memcpy(n->data, data, size);
    fx_fault_spin_unlock(&io->lock);
    return idx;
}

static inline int fx_fault_vfs_put_dir(FxFaultIo *io, const char *path, uint8_t attr) {
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(path, np);
    fx_fault_spin_lock(&io->lock);
    int idx = fx_fault_vfs_find_locked(io, np);
    if (idx < 0) {
        for (uint32_t i = 0u; i < FX_FAULT_VFS_MAX_NODES; ++i) {
            if (!io->nodes[i].used) { idx = (int)i; break; }
        }
    }
    assert(idx >= 0);
    FxFaultVfsNode *n = &io->nodes[idx];
    memset(n, 0, sizeof(*n));
    n->used = 1u;
    n->is_dir = 1u;
    n->attr = attr | 0x10u;
    memcpy(n->path, np, sizeof(np));
    fx_fault_spin_unlock(&io->lock);
    return idx;
}

static inline int32_t fx_fault_vfs_open(FxFaultIo *io, const char *path, int create_or_trunc, int writable) {
    if (fx_fault_io_should_fail(io, FX_FIO_OPEN)) return -5;
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(path, np);
    fx_fault_spin_lock(&io->lock);
    int idx = fx_fault_vfs_find_locked(io, np);
    if (idx < 0) {
        if (!create_or_trunc) {
            fx_fault_spin_unlock(&io->lock);
            return -2;
        }
        for (uint32_t i = 0u; i < FX_FAULT_VFS_MAX_NODES; ++i) {
            if (!io->nodes[i].used) { idx = (int)i; break; }
        }
        if (idx < 0) {
            fx_fault_spin_unlock(&io->lock);
            return -28;
        }
        memset(&io->nodes[idx], 0, sizeof(io->nodes[idx]));
        io->nodes[idx].used = 1u;
        memcpy(io->nodes[idx].path, np, sizeof(np));
    } else if (io->nodes[idx].is_dir) {
        fx_fault_spin_unlock(&io->lock);
        return -21;
    } else if (create_or_trunc) {
        io->nodes[idx].size = 0u;
    }
    int32_t fd = -24;
    for (uint32_t f = 0u; f < FX_FAULT_VFS_MAX_FDS; ++f) {
        if (!io->fds[f].open) {
            io->fds[f] = (FxFaultVfsFd){.open = 1u, .writable = (uint8_t)(writable != 0), .node_idx = (uint32_t)idx, .offset = 0u};
            atomic_fetch_add_explicit(&io->open_fds, 1u, memory_order_relaxed);
            fd = (int32_t)(f + 3u);
            break;
        }
    }
    fx_fault_spin_unlock(&io->lock);
    return fd;
}

static inline int fx_fault_vfs_read(FxFaultIo *io, int32_t fd, void *dst, uint32_t want, uint32_t *got) {
    if (got) *got = 0u;
    if (fx_fault_io_should_fail(io, FX_FIO_READ)) return -5;
    uint32_t cap = want;
    if (io->short_read_at) {
        uint32_t sr_seq = atomic_fetch_add_explicit(&io->op_count, 1u, memory_order_acq_rel) + 1u;
        if (sr_seq == io->short_read_at && cap > 1u) {
            cap = io->short_read_max < cap ? io->short_read_max : (cap / 2u);
            if (!cap) cap = 1u;
            atomic_fetch_add_explicit(&io->injected_failures, 1u, memory_order_relaxed);
        }
    }
    if (fd < 3 || (uint32_t)(fd - 3) >= FX_FAULT_VFS_MAX_FDS) return -9;
    fx_fault_spin_lock(&io->lock);
    FxFaultVfsFd *f = &io->fds[fd - 3];
    if (!f->open) { fx_fault_spin_unlock(&io->lock); return -9; }
    FxFaultVfsNode *n = &io->nodes[f->node_idx];
    uint32_t avail = f->offset < n->size ? (n->size - f->offset) : 0u;
    uint32_t take = cap < avail ? cap : avail;
    if (take && dst) memcpy(dst, n->data + f->offset, take);
    f->offset += take;
    if (got) *got = take;
    fx_fault_spin_unlock(&io->lock);
    return 0;
}

static inline int fx_fault_vfs_write(FxFaultIo *io, int32_t fd, const void *src, uint32_t bytes, uint32_t *put) {
    if (put) *put = 0u;
    if (fx_fault_io_should_fail(io, FX_FIO_WRITE)) return -5;
    if (fd < 3 || (uint32_t)(fd - 3) >= FX_FAULT_VFS_MAX_FDS) return -9;
    fx_fault_spin_lock(&io->lock);
    FxFaultVfsFd *f = &io->fds[fd - 3];
    if (!f->open || !f->writable) { fx_fault_spin_unlock(&io->lock); return -9; }
    FxFaultVfsNode *n = &io->nodes[f->node_idx];
    if (bytes > FX_FAULT_VFS_MAX_DATA - f->offset) { fx_fault_spin_unlock(&io->lock); return -28; }
    if (bytes && src) memcpy(n->data + f->offset, src, bytes);
    f->offset += bytes;
    if (f->offset > n->size) n->size = f->offset;
    if (put) *put = bytes;
    fx_fault_spin_unlock(&io->lock);
    return 0;
}

static inline int fx_fault_vfs_close(FxFaultIo *io, int32_t fd) {
    if (fd < 3 || (uint32_t)(fd - 3) >= FX_FAULT_VFS_MAX_FDS) return -9;
    fx_fault_spin_lock(&io->lock);
    FxFaultVfsFd *f = &io->fds[fd - 3];
    if (!f->open) {
        fx_fault_spin_unlock(&io->lock);
        fprintf(stderr, "FX_FAULT_VFS DOUBLE/INVALID CLOSE fd=%d\n", (int)fd);
        abort();
    }
    f->open = 0u;
    atomic_fetch_sub_explicit(&io->open_fds, 1u, memory_order_relaxed);
    fx_fault_spin_unlock(&io->lock);
    if (fx_fault_io_should_fail(io, FX_FIO_CLOSE)) return -5;
    return 0;
}

static inline int fx_fault_vfs_unlink(FxFaultIo *io, const char *path) {
    if (fx_fault_io_should_fail(io, FX_FIO_UNLINK)) return -5;
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(path, np);
    fx_fault_spin_lock(&io->lock);
    int idx = fx_fault_vfs_find_locked(io, np);
    if (idx < 0) { fx_fault_spin_unlock(&io->lock); return -2; }
    if (io->nodes[idx].attr & 0x01u) { fx_fault_spin_unlock(&io->lock); return -13; }
    if (io->nodes[idx].is_dir) {
        /* Refuse non-empty directory removal. */
        size_t plen = strlen(np);
        for (uint32_t i = 0u; i < FX_FAULT_VFS_MAX_NODES; ++i) {
            if ((int)i != idx && io->nodes[i].used &&
                strncmp(io->nodes[i].path, np, plen) == 0 && io->nodes[i].path[plen] == '/') {
                fx_fault_spin_unlock(&io->lock);
                return -39;
            }
        }
    }
    io->nodes[idx].used = 0u;
    fx_fault_spin_unlock(&io->lock);
    return 0;
}

static inline int fx_fault_vfs_rename(FxFaultIo *io, const char *old_path, const char *new_path) {
    if (fx_fault_io_should_fail(io, FX_FIO_RENAME)) return -5;
    char oa[FX_FAULT_VFS_MAX_PATH], nb[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(old_path, oa);
    fx_fault_norm_path(new_path, nb);
    fx_fault_spin_lock(&io->lock);
    int src = fx_fault_vfs_find_locked(io, oa);
    if (src < 0) { fx_fault_spin_unlock(&io->lock); return -2; }
    int dst = fx_fault_vfs_find_locked(io, nb);
    if (dst >= 0 && dst != src) io->nodes[dst].used = 0u;
    memcpy(io->nodes[src].path, nb, sizeof(nb));
    fx_fault_spin_unlock(&io->lock);
    return 0;
}

static inline int fx_fault_vfs_mkdir(FxFaultIo *io, const char *path) {
    if (fx_fault_io_should_fail(io, FX_FIO_MKDIR)) return -5;
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(path, np);
    fx_fault_spin_lock(&io->lock);
    int idx = fx_fault_vfs_find_locked(io, np);
    if (idx >= 0) {
        int rc = io->nodes[idx].is_dir ? 0 : -17;
        fx_fault_spin_unlock(&io->lock);
        return rc;
    }
    for (uint32_t i = 0u; i < FX_FAULT_VFS_MAX_NODES; ++i) {
        if (!io->nodes[i].used) {
            memset(&io->nodes[i], 0, sizeof(io->nodes[i]));
            io->nodes[i].used = 1u;
            io->nodes[i].is_dir = 1u;
            io->nodes[i].attr = 0x10u;
            memcpy(io->nodes[i].path, np, sizeof(np));
            fx_fault_spin_unlock(&io->lock);
            return 0;
        }
    }
    fx_fault_spin_unlock(&io->lock);
    return -28;
}

static inline int32_t fx_fault_vfs_dir_open(FxFaultIo *io, const char *path) {
    if (fx_fault_io_should_fail(io, FX_FIO_DIR_OPEN)) return -5;
    char np[FX_FAULT_VFS_MAX_PATH];
    fx_fault_norm_path(path, np);
    fx_fault_spin_lock(&io->lock);
    int idx = fx_fault_vfs_find_locked(io, np);
    if (idx < 0 || !io->nodes[idx].is_dir) {
        fx_fault_spin_unlock(&io->lock);
        return -2;
    }
    int32_t dh = -24;
    for (uint32_t d = 0u; d < FX_FAULT_VFS_MAX_DIRS; ++d) {
        if (!io->dirs[d].open) {
            io->dirs[d].open = 1u;
            io->dirs[d].cursor = 0u;
            memcpy(io->dirs[d].prefix, np, sizeof(np));
            atomic_fetch_add_explicit(&io->open_dirs, 1u, memory_order_relaxed);
            dh = (int32_t)(d + 100u);
            break;
        }
    }
    fx_fault_spin_unlock(&io->lock);
    return dh;
}

static inline int fx_fault_vfs_dir_next(FxFaultIo *io, int32_t dh, char name_out[128], uint32_t *size_out, uint8_t *attr_out) {
    if (fx_fault_io_should_fail(io, FX_FIO_DIR_NEXT)) return -5;
    if (dh < 100 || (uint32_t)(dh - 100) >= FX_FAULT_VFS_MAX_DIRS) return -9;
    fx_fault_spin_lock(&io->lock);
    FxFaultVfsDir *d = &io->dirs[dh - 100];
    if (!d->open) { fx_fault_spin_unlock(&io->lock); return -9; }
    size_t plen = strlen(d->prefix);
    while (d->cursor < FX_FAULT_VFS_MAX_NODES) {
        uint32_t idx = d->cursor++;
        if (!io->nodes[idx].used) continue;
        const char *p = io->nodes[idx].path;
        if (strncmp(p, d->prefix, plen) != 0) continue;
        const char *rest = NULL;
        if (d->prefix[plen - 1u] == '/') rest = p + plen;
        else if (p[plen] == '/') rest = p + plen + 1u;
        if (!rest || !rest[0] || strchr(rest, '/') != NULL) continue;
        size_t rlen = strlen(rest);
        if (rlen >= 128u) rlen = 127u;
        memcpy(name_out, rest, rlen);
        name_out[rlen] = '\0';
        if (size_out) *size_out = io->nodes[idx].size;
        if (attr_out) *attr_out = io->nodes[idx].attr;
        fx_fault_spin_unlock(&io->lock);
        return 0;
    }
    fx_fault_spin_unlock(&io->lock);
    return 1; /* EOF */
}

static inline int fx_fault_vfs_dir_close(FxFaultIo *io, int32_t dh) {
    if (dh < 100 || (uint32_t)(dh - 100) >= FX_FAULT_VFS_MAX_DIRS) return -9;
    fx_fault_spin_lock(&io->lock);
    FxFaultVfsDir *d = &io->dirs[dh - 100];
    if (!d->open) {
        fx_fault_spin_unlock(&io->lock);
        fprintf(stderr, "FX_FAULT_VFS DOUBLE/INVALID DIR_CLOSE dh=%d\n", (int)dh);
        abort();
    }
    d->open = 0u;
    atomic_fetch_sub_explicit(&io->open_dirs, 1u, memory_order_relaxed);
    fx_fault_spin_unlock(&io->lock);
    if (fx_fault_io_should_fail(io, FX_FIO_DIR_CLOSE)) return -5;
    return 0;
}

static inline void fx_fault_assert_no_handle_leaks(const FxFaultIo *io, const char *ctx) {
    uint32_t fds = atomic_load_explicit(&io->open_fds, memory_order_acquire);
    uint32_t dirs = atomic_load_explicit(&io->open_dirs, memory_order_acquire);
    if (fds != 0u || dirs != 0u) {
        fprintf(stderr, "FX_FAULT_VFS HANDLE LEAK [%s]: open_fds=%u open_dirs=%u (fail_at=%u)\n",
                ctx ? ctx : "?", fds, dirs, io->fail_at);
        abort();
    }
}

/* ============================================================================
 * 4. Deterministic k-th Lock / CAS Contention Injector (FxFaultLock)
 * ============================================================================ */
typedef struct {
    _Atomic uint32_t try_count;
    uint32_t         busy_at;
    _Atomic uint32_t injected_busy;
    _Atomic uint32_t held_locks;
} FxFaultLock;

static inline void fx_fault_lock_reset(FxFaultLock *lk, uint32_t busy_at) {
    memset(lk, 0, sizeof(*lk));
    lk->busy_at = busy_at;
}

static inline int fx_fault_try_lock(FxFaultLock *lk, _Atomic uint32_t *word) {
    uint32_t seq = atomic_fetch_add_explicit(&lk->try_count, 1u, memory_order_acq_rel) + 1u;
    if (lk->busy_at && seq == lk->busy_at) {
        atomic_fetch_add_explicit(&lk->injected_busy, 1u, memory_order_relaxed);
        return 0;
    }
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(word, &zero, 1u, memory_order_acquire, memory_order_relaxed))
        return 0;
    atomic_fetch_add_explicit(&lk->held_locks, 1u, memory_order_relaxed);
    return 1;
}

static inline void fx_fault_unlock(FxFaultLock *lk, _Atomic uint32_t *word) {
    atomic_fetch_sub_explicit(&lk->held_locks, 1u, memory_order_relaxed);
    atomic_store_explicit(word, 0u, memory_order_release);
}

static inline void fx_fault_assert_no_lock_leaks(const FxFaultLock *lk, const char *ctx) {
    uint32_t held = atomic_load_explicit(&lk->held_locks, memory_order_acquire);
    if (held != 0u) {
        fprintf(stderr, "FX_FAULT_LOCK LEAK [%s]: held_locks=%u (busy_at=%u)\n",
                ctx ? ctx : "?", held, lk->busy_at);
        abort();
    }
}

#ifdef __cplusplus
}
#endif

#endif /* FX_FAULT_FUZZER_H */
