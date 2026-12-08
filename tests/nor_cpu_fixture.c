#include "fenestra_nor_cpu.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

#define PAGE_COUNT 12u
#define ROOT_SLOTS 3u
#define VA_BASE UINT64_C(0x40200000)

typedef struct {
    uint64_t pa;
    uint32_t attr;
    int mapped;
} Pte;

typedef struct {
    Pte entries[PAGE_COUNT];
} L3Table;

typedef struct {
    uint64_t roots[ROOT_SLOTS];
    uint32_t root_count;
    L3Table tables[ROOT_SLOTS];
    L3Table *root_table[ROOT_SLOTS];
    uint8_t nor_pages[PAGE_COUNT][FX_NOR_CPU_PAGE];
    uint8_t replacement[PAGE_COUNT * FX_NOR_CPU_PAGE];
    uint64_t tlb_pa[ROOT_SLOTS][PAGE_COUNT];
    uint32_t tlb_attr[ROOT_SLOTS][PAGE_COUNT];
    int tlb_valid[ROOT_SLOTS][PAGE_COUNT];
    int icache_dirty;
    uint32_t snapshot_busy;
    FxResult snapshot_error;
    FxResult transaction_error;
    int fail_map_on_call, fail_unmap_on_call, fail_sync_on_call;
    int map_calls, unmap_calls, sync_calls, tx_calls;
    uint32_t fail_release;
    uint32_t allocs, frees;
    uint32_t free_l3_tables;
} FakeMmu;

static FakeMmu g_mmu;

static void *mem_alloc(size_t n) { return malloc(n); }
static void mem_free(void *p) { free(p); }

typedef struct {
    void *raw;
    uint32_t bytes;
} MemToken;

static FxResult mem_reserve(void *ctx, uint32_t bytes, FxOverlayAllocation *out) {
    FakeMmu *m = ctx;
    if (bytes > UINT32_MAX - 4096u - sizeof(MemToken)) return FX_BUDGET;
    uint8_t *raw = mem_alloc(bytes + 4096u + sizeof(MemToken));
    if (!raw) return FX_BUDGET;
    uintptr_t aligned = ((uintptr_t)raw + sizeof(MemToken) + 4095u) & ~(uintptr_t)4095u;
    MemToken *tok = (MemToken *)(aligned - sizeof(MemToken));
    tok->raw = raw;
    tok->bytes = bytes;
    ++m->allocs;
    *out = (FxOverlayAllocation){.data = (uint8_t *)aligned, .capacity = bytes, .token = (uintptr_t)tok};
    return FX_OK;
}
static FxResult mem_release(void *ctx, uint64_t token) {
    FakeMmu *m = ctx;
    if (m->fail_release) return FX_CLOSE;
    MemToken *tok = (MemToken *)(uintptr_t)token;
    mem_free(tok->raw);
    ++m->frees;
    return FX_OK;
}

static int root_idx(const FakeMmu *m, uint64_t root) {
    for (uint32_t i = 0; i < m->root_count; ++i)
        if (m->roots[i] == root) return (int)i;
    return -1;
}

static FxResult fake_roots(void *ctx, uint64_t *out, uint32_t cap, uint32_t *req) {
    FakeMmu *m = ctx;
    *req = m->root_count;
    if (cap < m->root_count) return FX_BUDGET;
    if (!out) return FX_ARGUMENT;
    for (uint32_t i = 0; i < m->root_count; ++i) out[i] = m->roots[i];
    return FX_OK;
}

static FxResult fake_query(void *ctx, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    FakeMmu *m = ctx;
    int r = root_idx(m, root);
    if (r < 0) return FX_STALE;
    if (va < VA_BASE || va >= VA_BASE + (uint64_t)PAGE_COUNT * FX_NOR_CPU_PAGE || (va & 4095u))
        return FX_IO;
    uint32_t idx = (uint32_t)((va - VA_BASE) / FX_NOR_CPU_PAGE);
    const Pte *e = &m->root_table[r]->entries[idx];
    if (!e->mapped) return FX_EMPTY;
    *pa = e->pa;
    *attr = e->attr;
    return FX_OK;
}

static FxResult fake_read(void *ctx, uint64_t va, void *dst, uint32_t bytes) {
    FakeMmu *m = ctx;
    assert(va >= VA_BASE && va + bytes <= VA_BASE + (uint64_t)PAGE_COUNT * FX_NOR_CPU_PAGE);
    assert((va & 4095u) == 0 && bytes == FX_NOR_CPU_PAGE);
    uint32_t idx = (uint32_t)((va - VA_BASE) / FX_NOR_CPU_PAGE);
    assert(m->root_table[0]->entries[idx].mapped);
    memcpy(dst, m->nor_pages[idx], bytes);
    return FX_OK;
}

static FxResult fake_physical(void *ctx, uintptr_t ram, uint64_t *pa) {
    (void)ctx;
    assert((ram & 4095u) == 0);
    *pa = UINT64_C(0xa10000000) + (uint64_t)(ram & UINT64_C(0x0fffffff));
    return FX_OK;
}

static FxResult fake_unmap(void *ctx, uint64_t root, uint64_t va) {
    FakeMmu *m = ctx;
    ++m->unmap_calls;
    if (m->fail_unmap_on_call && m->unmap_calls == m->fail_unmap_on_call) return FX_IO;
    int r = root_idx(m, root);
    if (r < 0) return FX_STALE;
    uint32_t idx = (uint32_t)((va - VA_BASE) / FX_NOR_CPU_PAGE);
    Pte *e = &m->root_table[r]->entries[idx];
    /* Must never unmap an already-unmapped PTE. */
    assert(e->mapped);
    e->mapped = 0;
    e->pa = 0;
    e->attr = 0;
    return FX_OK;
}

static FxResult fake_map(void *ctx, uint64_t root, uint64_t va, uint64_t pa, uint32_t attr) {
    FakeMmu *m = ctx;
    ++m->map_calls;
    if (m->fail_map_on_call && m->map_calls == m->fail_map_on_call) return FX_IO;
    int r = root_idx(m, root);
    if (r < 0) return FX_STALE;
    uint32_t idx = (uint32_t)((va - VA_BASE) / FX_NOR_CPU_PAGE);
    Pte *e = &m->root_table[r]->entries[idx];
    /* Break-before-make requires PTE to be unmapped before map. */
    assert(!e->mapped);
    e->mapped = 1;
    e->pa = pa;
    e->attr = attr;
    m->icache_dirty = 1;
    return FX_OK;
}

static FxResult fake_sync(void *ctx, uintptr_t ram, uint32_t bytes, uint32_t instructions) {
    FakeMmu *m = ctx;
    ++m->sync_calls;
    if (m->fail_sync_on_call && m->sync_calls == m->fail_sync_on_call) return FX_IO;
    if (!ram && !bytes) {
        for (uint32_t r = 0; r < m->root_count; ++r) {
            for (uint32_t p = 0; p < PAGE_COUNT; ++p) {
                const Pte *e = &m->root_table[r]->entries[p];
                m->tlb_valid[r][p] = e->mapped;
                m->tlb_pa[r][p] = e->pa;
                m->tlb_attr[r][p] = e->attr;
            }
        }
    }
    if (instructions) m->icache_dirty = 0;
    return FX_OK;
}

static FxResult fake_snapshot(void *ctx, FxResult (*body)(void *), void *arg) {
    FakeMmu *m = ctx;
    if (m->snapshot_busy) { --m->snapshot_busy; return FX_BUSY; }
    if (m->snapshot_error != FX_OK) return m->snapshot_error;
    return body(arg);
}

static FxResult fake_transaction(void *ctx, FxResult (*body)(void *), void *arg) {
    FakeMmu *m = ctx;
    ++m->tx_calls;
    if (m->transaction_error != FX_OK) return m->transaction_error;
    return body(arg);
}

static FxResult fake_target(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    if (va < VA_BASE + FX_NOR_CPU_PAGE || va + bytes > VA_BASE + (uint64_t)PAGE_COUNT * FX_NOR_CPU_PAGE)
        return FX_CAPABILITY;
    return FX_OK;
}

static uint32_t fake_free_tables(void *ctx) {
    FakeMmu *m = ctx;
    return m->free_l3_tables;
}

static void init_mmu(FakeMmu *m, uint32_t roots, int share_l3) {
    memset(m, 0, sizeof(*m));
    m->root_count = roots;
    m->free_l3_tables = 32u;
    for (uint32_t r = 0; r < roots; ++r) {
        m->roots[r] = UINT64_C(0xa08000000) + (uint64_t)r * 0x1000u;
        m->root_table[r] = (share_l3 && r > 0) ? &m->tables[0] : &m->tables[r];
    }
    for (uint32_t p = 0; p < PAGE_COUNT; ++p) {
        for (uint32_t i = 0; i < FX_NOR_CPU_PAGE; ++i)
            m->nor_pages[p][i] = (uint8_t)((p * 17u + i * 31u) & 0xffu);
        for (uint32_t r = 0; r < roots; ++r) {
            m->root_table[r]->entries[p] = (Pte){
                .pa = UINT64_C(0x40200000) + (uint64_t)p * FX_NOR_CPU_PAGE,
                .attr = 0x12u + (r & 1u),
                .mapped = 1,
            };
        }
    }
    fake_sync(m, 0u, 0u, 1u);
}

static FxNorCpuPort make_port(FakeMmu *m) {
    return (FxNorCpuPort){
        .context = m, .roots = fake_roots, .query = fake_query, .read = fake_read,
        .physical = fake_physical, .unmap = fake_unmap, .map = fake_map,
        .sync = fake_sync, .snapshot = fake_snapshot, .transaction = fake_transaction,
        .target = fake_target, .free_tables = fake_free_tables,
    };
}

static FxOverlayMemory make_mem(FakeMmu *m) {
    return (FxOverlayMemory){.context = m, .reserve = mem_reserve, .release = mem_release};
}

static void sha256_bytes(const void *p, uint32_t n, uint8_t out[32]) {
    FxSha256 h; fx_sha256_init(&h);
    assert(fx_sha256_update(&h, p, n) == FX_OK);
    fx_sha256_final(&h, out);
}

static void test_multi_root_unaligned_and_restore(void) {
    init_mmu(&g_mmu, 3u, 0);
    uint64_t addr = VA_BASE + FX_NOR_CPU_PAGE + 123u;
    uint32_t len = FX_NOR_CPU_PAGE + 500u; /* spans pages 1 and 2 */
    uint8_t orig[FX_NOR_CPU_PAGE + 500u], repl[FX_NOR_CPU_PAGE + 500u];
    memcpy(orig, &g_mmu.nor_pages[1][123], len);
    for (uint32_t i = 0; i < len; ++i) repl[i] = (uint8_t)(orig[i] ^ 0xa5u);
    uint8_t digest[32]; sha256_bytes(orig, len, digest);

    FxNorCpuImage job = {0};
    g_mmu.snapshot_busy = 2u;
    assert(fx_nor_cpu_begin(&job, make_port(&g_mmu), make_mem(&g_mmu), addr, repl, len, digest) == FX_OK);
    assert(fx_nor_cpu_step(&job, FX_NOR_CPU_PAGE) == FX_BUSY);
    assert(fx_nor_cpu_step(&job, FX_NOR_CPU_PAGE) == FX_BUSY);
    assert(fx_nor_cpu_step(&job, FX_NOR_CPU_PAGE) == FX_BUSY); /* 1 page done, 1 remaining */
    assert(fx_nor_cpu_step(&job, FX_NOR_CPU_PAGE) == FX_OK);
    assert(job.phase == FX_NOR_CPU_READY);

    /* Verify leading & trailing untouched bytes on copied pages, plus patched middle. */
    assert(memcmp(job.image, g_mmu.nor_pages[1], 123u) == 0);
    assert(memcmp(job.image + 123u, repl, len) == 0);
    assert(memcmp(job.image + 123u + len,
                  &g_mmu.nor_pages[2][123u + len - FX_NOR_CPU_PAGE],
                  2u * FX_NOR_CPU_PAGE - (123u + len)) == 0);

    assert(fx_nor_cpu_publish(&job) == FX_OK);
    assert(job.phase == FX_NOR_CPU_MAPPED && job.escaped == 1u && !g_mmu.icache_dirty);
    for (uint32_t r = 0; r < 3u; ++r) {
        for (uint32_t p = 1u; p <= 2u; ++p) {
            assert(g_mmu.tlb_valid[r][p]);
            assert(g_mmu.tlb_pa[r][p] == job.page[p - 1u].physical);
            assert(g_mmu.tlb_attr[r][p] == (0x12u + (r & 1u)));
        }
    }
    assert(fx_nor_cpu_cancel(&job) == FX_BUSY);

    /* Restore failure with clean rollback back to replacement keeps MAPPED + escaped! */
    g_mmu.fail_map_on_call = g_mmu.map_calls + 2;
    assert(fx_nor_cpu_restore(&job) == FX_IO);
    assert(job.phase == FX_NOR_CPU_MAPPED && job.escaped == 1u);
    assert(fx_nor_cpu_cancel(&job) == FX_BUSY);
    for (uint32_t r = 0; r < 3u; ++r)
        for (uint32_t p = 1u; p <= 2u; ++p)
            assert(g_mmu.tlb_pa[r][p] == job.page[p - 1u].physical);

    /* Retry restore succeeds; escaped RAM stays retained until reboot. */
    g_mmu.fail_map_on_call = 0;
    assert(fx_nor_cpu_restore(&job) == FX_OK);
    assert(job.phase == FX_NOR_CPU_RESTORED && job.escaped == 1u);
    for (uint32_t r = 0; r < 3u; ++r)
        for (uint32_t p = 1u; p <= 2u; ++p)
            assert(g_mmu.tlb_pa[r][p] == UINT64_C(0x40200000) + (uint64_t)p * FX_NOR_CPU_PAGE);
    assert(fx_nor_cpu_cancel(&job) == FX_BUSY);
    assert(g_mmu.allocs - g_mmu.frees == 1u);
}

static void test_shared_l3_and_map_failure_rollback(void) {
    init_mmu(&g_mmu, 3u, 1); /* 3 roots sharing one L3 table */
    uint64_t addr = VA_BASE + 2u * FX_NOR_CPU_PAGE;
    uint32_t len = 2u * FX_NOR_CPU_PAGE;
    uint8_t repl[2u * FX_NOR_CPU_PAGE];
    memset(repl, 0x55, sizeof(repl));
    uint8_t digest[32]; sha256_bytes(&g_mmu.nor_pages[2][0], len, digest);

    FxNorCpuImage job = {0};
    assert(fx_nor_cpu_begin(&job, make_port(&g_mmu), make_mem(&g_mmu), addr, repl, len, digest) == FX_OK);
    assert(fx_nor_cpu_step(&job, 4u * FX_NOR_CPU_PAGE) == FX_OK);

    /* Fail map() on page 2 after unmap() succeeded -> rollback must map page 2 without unmapping it! */
    g_mmu.fail_map_on_call = 2;
    assert(fx_nor_cpu_publish(&job) == FX_IO);
    assert(job.phase == FX_NOR_CPU_FAILED && job.escaped == 0u);
    assert(g_mmu.root_table[0]->entries[2].mapped &&
           g_mmu.root_table[0]->entries[2].pa == UINT64_C(0x40200000) + 2u * FX_NOR_CPU_PAGE);
    assert(g_mmu.root_table[0]->entries[3].mapped &&
           g_mmu.root_table[0]->entries[3].pa == UINT64_C(0x40200000) + 3u * FX_NOR_CPU_PAGE);
    assert(fx_nor_cpu_cancel(&job) == FX_OK);
    assert(g_mmu.allocs == g_mmu.frees);
}

static void test_uncertain_wait_and_rollback_failure(void) {
    init_mmu(&g_mmu, 2u, 0);
    uint64_t addr = VA_BASE + 3u * FX_NOR_CPU_PAGE;
    uint32_t len = FX_NOR_CPU_PAGE;
    uint8_t repl[FX_NOR_CPU_PAGE];
    memset(repl, 0x99, sizeof(repl));
    uint8_t digest[32]; sha256_bytes(&g_mmu.nor_pages[3][0], len, digest);

    /* Case A: native wait returns FX_CLOSE during publish -> UNCERTAIN + escaped=1 */
    FxNorCpuImage job = {0};
    assert(fx_nor_cpu_begin(&job, make_port(&g_mmu), make_mem(&g_mmu), addr, repl, len, digest) == FX_OK);
    assert(fx_nor_cpu_step(&job, FX_NOR_CPU_PAGE) == FX_OK);
    g_mmu.transaction_error = FX_CLOSE;
    assert(fx_nor_cpu_publish(&job) == FX_CLOSE);
    assert(job.phase == FX_NOR_CPU_UNCERTAIN && job.escaped == 1u);
    assert(fx_nor_cpu_cancel(&job) == FX_CLOSE);
    assert(g_mmu.allocs - g_mmu.frees == 1u);

    /* Case B: rollback fails (unmap fails during rollback) -> UNCERTAIN + escaped=1 */
    init_mmu(&g_mmu, 2u, 0);
    FxNorCpuImage job2 = {0};
    assert(fx_nor_cpu_begin(&job2, make_port(&g_mmu), make_mem(&g_mmu), addr, repl, len, digest) == FX_OK);
    assert(fx_nor_cpu_step(&job2, FX_NOR_CPU_PAGE) == FX_OK);
    g_mmu.fail_map_on_call = 2; /* root 1 map fails */
    g_mmu.fail_unmap_on_call = 3; /* root 0 rollback unmap fails */
    assert(fx_nor_cpu_publish(&job2) == FX_CLOSE);
    assert(job2.phase == FX_NOR_CPU_UNCERTAIN && job2.escaped == 1u);
    assert(fx_nor_cpu_cancel(&job2) == FX_CLOSE);

    /* Case C: root changes between prepare and publish -> STALE clean fail */
    init_mmu(&g_mmu, 2u, 0);
    FxNorCpuImage job3 = {0};
    assert(fx_nor_cpu_begin(&job3, make_port(&g_mmu), make_mem(&g_mmu), addr, repl, len, digest) == FX_OK);
    assert(fx_nor_cpu_step(&job3, FX_NOR_CPU_PAGE) == FX_OK);
    g_mmu.roots[1] += 0x1000u;
    assert(fx_nor_cpu_publish(&job3) == FX_STALE);
    assert(job3.phase == FX_NOR_CPU_FAILED && job3.escaped == 0u);
    assert(fx_nor_cpu_cancel(&job3) == FX_OK);

    /* Case D: prepare snapshot FX_CLOSE -> UNCERTAIN + escaped=1 */
    init_mmu(&g_mmu, 1u, 0);
    FxNorCpuImage job4 = {0};
    assert(fx_nor_cpu_begin(&job4, make_port(&g_mmu), make_mem(&g_mmu), addr, repl, len, digest) == FX_OK);
    g_mmu.snapshot_error = FX_CLOSE;
    assert(fx_nor_cpu_step(&job4, FX_NOR_CPU_PAGE) == FX_CLOSE);
    assert(job4.phase == FX_NOR_CPU_UNCERTAIN && job4.escaped == 1u);
    assert(fx_nor_cpu_cancel(&job4) == FX_CLOSE);

    /* Case E: protected target range rejected */
    FxNorCpuImage job5 = {0};
    assert(fx_nor_cpu_begin(&job5, make_port(&g_mmu), make_mem(&g_mmu), VA_BASE, repl, len, digest) == FX_CAPABILITY);

    /* Case F: insufficient MMU L3 table pool rejects with FX_BUDGET before mutating any PTE */
    init_mmu(&g_mmu, 3u, 0);
    g_mmu.free_l3_tables = 2u; /* needs 1 block * 3 roots = 3 */
    FxNorCpuImage job6 = {0};
    assert(fx_nor_cpu_begin(&job6, make_port(&g_mmu), make_mem(&g_mmu), addr, repl, len, digest) == FX_OK);
    assert(fx_nor_cpu_step(&job6, FX_NOR_CPU_PAGE) == FX_OK);
    assert(fx_nor_cpu_publish(&job6) == FX_BUDGET);
    assert(g_mmu.unmap_calls == 0 && g_mmu.map_calls == 0 && job6.phase == FX_NOR_CPU_FAILED);
    assert(fx_nor_cpu_cancel(&job6) == FX_OK);
}

int main(void) {
    test_multi_root_unaligned_and_restore();
    test_shared_l3_and_map_failure_rollback();
    test_uncertain_wait_and_rollback_failure();
    return 0;
}
