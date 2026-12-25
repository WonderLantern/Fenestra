#include "fenestra_nor_redirect_port.h"
#include "fenestra_capacity.h"
#include "fenestra_machine.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *r, const char *name) { (void)r; (void)name; return NULL; }
FxCapacityDomain *fx_capacity_find_card_domain(FxCapacityRegistry *r) { (void)r; return NULL; }
FxCapacityClaim fx_capacity_file_open(FxCapacityDomain *d, int32_t res) { (void)d; (void)res; return (FxCapacityClaim){0}; }
void fx_capacity_release(FxCapacityClaim *c, uint32_t res) { (void)c; (void)res; }

static unsigned allocations, frees, source_reads, describes;
static uint8_t original[80000], replacement[80000];
static uint32_t read_busy;
static unsigned cleaned_bytes;
static uint32_t clean_busy;
static uintptr_t pending_address;
static uint32_t pending_bytes;

static void *alloc(uint32_t n, uint32_t flags) { assert(!flags); ++allocations; return malloc(n); }
static void release(void *p) { ++frees; free(p); }
static const FxNamedBinding bindings[] = {
    {"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, 0, 0, (uintptr_t)alloc, {0}},
    {"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, 0, 0, 0, (uintptr_t)release, {0}},
};
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    (void)o;
    for (unsigned i = 0; i < 2; ++i)
        if (!strcmp(bindings[i].name, name)) return &bindings[i];
    return NULL;
}
static FxResult words(void *context, uint64_t mapped, uint64_t physical, uint32_t *out, uint32_t count) {
    (void)context;
    assert(mapped == physical && mapped >= 0x40000000u && count <= 64);
    ++source_reads;
    if (read_busy) { --read_busy; return FX_BUSY; }
    assert(mapped - 0x40000000u + count * 4 <= sizeof(original) + 32u);
    for (uint32_t i = 0; i < count * 4u; ++i) {
        uint64_t at = mapped - 0x40000000u + i;
        ((uint8_t *)out)[i] = at >= 13u && at - 13u < sizeof(original) ? original[at - 13u] : 0x5au;
    }
    return FX_OK;
}
static uint8_t res8_cache[512], res9_cache[512];
static uint32_t describe(uint32_t id, FxNorResourceInfo *info) {
    ++describes;
    if (id == 8) {
        *info = (FxNorResourceInfo){(uintptr_t)res8_cache, 0x40000000u + FX_NOR_CPU_PAGE, 64u, sizeof(res8_cache), FX_NOR_CPU_PAGE, 0};
        return 1;
    }
    if (id == 9) {
        *info = (FxNorResourceInfo){(uintptr_t)res9_cache, 0x40000000u + 8u * FX_NOR_CPU_PAGE, 0u, sizeof(res9_cache), FX_NOR_CPU_PAGE, 0};
        return 1;
    }
    return 0;
}
static void digest(const void *p, size_t n, uint8_t out[32]) {
    FxSha256 h; fx_sha256_init(&h); assert(fx_sha256_update(&h, p, n) == FX_OK); fx_sha256_final(&h, out);
}
static FxNorRedirectRegistry registry;
static const FxNorWindow window = {{0x40000000u, 0x40000000u, 0, sizeof(original) + 32u}, {NULL, words}};

#define CODE_PAGES 8u
#define CODE_BASE UINT64_C(0x40000000)
#define CODE_BEGIN (CODE_BASE + FX_NOR_CPU_PAGE)
static uint64_t cpu_mapped_pa[CODE_PAGES];
static uint8_t *cpu_mapped_ram[CODE_PAGES];
static uint32_t cpu_attr[CODE_PAGES];
static int cpu_present[CODE_PAGES];
static FxResult cpu_tx_error = FX_OK;
static int cpu_fail_map_once;
static int cpu_tx_calls;
static uint32_t cpu_free_tables_count = 32u;
static uintptr_t last_phys_ram;
static uint64_t last_phys_pa;

static FxResult cpu_roots(void *ctx, uint64_t *out, uint32_t cap, uint32_t *req) {
    (void)ctx; *req = 1u; if (cap < 1u) return FX_BUDGET; if (!out) return FX_ARGUMENT;
    out[0] = UINT64_C(0xa08000000); return FX_OK;
}
static FxResult cpu_query(void *ctx, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)ctx; (void)root;
    if (va < CODE_BASE || va >= CODE_BASE + (uint64_t)CODE_PAGES * FX_NOR_CPU_PAGE || (va & 4095u)) return FX_IO;
    uint32_t idx = (uint32_t)((va - CODE_BASE) / FX_NOR_CPU_PAGE);
    if (!cpu_present[idx]) return FX_EMPTY;
    *pa = cpu_mapped_pa[idx]; *attr = cpu_attr[idx]; return FX_OK;
}
static FxResult cpu_read(void *ctx, uint64_t va, void *dst, uint32_t bytes) {
    (void)ctx; assert(va >= CODE_BASE && va + bytes <= CODE_BASE + (uint64_t)CODE_PAGES * FX_NOR_CPU_PAGE);
    for (uint32_t i = 0u; i < bytes; ++i) {
        uint64_t at = va + i - CODE_BASE;
        ((uint8_t *)dst)[i] = at >= 13u && at - 13u < sizeof(original) ? original[at - 13u] : 0x5au;
    }
    return FX_OK;
}
static FxResult cpu_physical(void *ctx, uintptr_t ram, uint64_t *pa) {
    (void)ctx; assert((ram & 4095u) == 0u);
    *pa = UINT64_C(0xa20000000) + (uint64_t)(ram & UINT64_C(0x0fffffff));
    last_phys_ram = ram; last_phys_pa = *pa; return FX_OK;
}
static FxResult cpu_unmap(void *ctx, uint64_t root, uint64_t va) {
    (void)ctx; (void)root;
    uint32_t idx = (uint32_t)((va - CODE_BASE) / FX_NOR_CPU_PAGE);
    assert(cpu_present[idx]); cpu_present[idx] = 0; cpu_mapped_pa[idx] = 0; cpu_mapped_ram[idx] = NULL; return FX_OK;
}
static FxResult cpu_map(void *ctx, uint64_t root, uint64_t va, uint64_t pa, uint32_t attr) {
    (void)ctx; (void)root;
    if (cpu_fail_map_once) { --cpu_fail_map_once; return FX_IO; }
    uint32_t idx = (uint32_t)((va - CODE_BASE) / FX_NOR_CPU_PAGE);
    assert(!cpu_present[idx]); cpu_present[idx] = 1; cpu_mapped_pa[idx] = pa; cpu_attr[idx] = attr;
    cpu_mapped_ram[idx] = (pa == last_phys_pa) ? (uint8_t *)last_phys_ram : NULL;
    return FX_OK;
}
static FxResult cpu_sync(void *ctx, uintptr_t ram, uint32_t bytes, uint32_t insn) {
    (void)ctx; (void)ram; (void)bytes; (void)insn; return FX_OK;
}
static FxResult cpu_snapshot(void *ctx, FxResult (*body)(void *), void *arg) {
    (void)ctx; if (read_busy) { --read_busy; return FX_BUSY; } return body(arg);
}
static FxResult cpu_tx(void *ctx, FxResult (*body)(void *), void *arg) {
    (void)ctx; ++cpu_tx_calls; if (cpu_tx_error != FX_OK) return cpu_tx_error; return body(arg);
}
static FxResult cpu_target(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    if (va < CODE_BEGIN || va + bytes > CODE_BASE + (uint64_t)CODE_PAGES * FX_NOR_CPU_PAGE) return FX_CAPABILITY;
    /* Simulate a 4-byte displaced route guard at page 3 + 0x100..0x104. */
    uint64_t route_site = CODE_BASE + 3u * FX_NOR_CPU_PAGE + 0x100u;
    if (va < route_site + 4u && route_site < va + bytes) return FX_CAPABILITY;
    return FX_OK;
}
static uint32_t cpu_free_tables(void *ctx) { (void)ctx; return cpu_free_tables_count; }
static FxNorCpuPort make_cpu_port(const void *ctx) {
    return (FxNorCpuPort){.context = (void *)ctx, .roots = cpu_roots, .query = cpu_query,
        .read = cpu_read, .physical = cpu_physical, .unmap = cpu_unmap, .map = cpu_map,
        .sync = cpu_sync, .snapshot = cpu_snapshot, .transaction = cpu_tx,
        .target = cpu_target, .free_tables = cpu_free_tables};
}

static _Atomic uintptr_t latched_res9_ptr;
static const FxNorLatchedSlot latched_slots[] = {
    {9u, 0u, (uintptr_t)&latched_res9_ptr},
};
static const FxNorRedirectPort port = {
    .window = &window, .describe = describe, .max_resource = 100,
    .cpu_port = make_cpu_port, .cpu_context = &port,
    .code_begin = CODE_BEGIN, .code_end = CODE_BASE + (uint64_t)CODE_PAGES * FX_NOR_CPU_PAGE,
    .latched_slots = latched_slots, .latched_count = 1u,
};
static FxResult clean(void *context, uint64_t address, uint32_t bytes, uint32_t op) {
    (void)context; assert(address && bytes && bytes <= 65536u && op == FX_MACHINE_CLEAN);
    if (pending_address) { assert(address == pending_address && bytes == pending_bytes); pending_address = 0; }
    if (clean_busy) { --clean_busy; pending_address = (uintptr_t)address; pending_bytes = bytes; return FX_BUSY; }
    cleaned_bytes += bytes; return FX_OK;
}
static const FxPlatform platform = {.io = {.cache = clean}};
static FxPlatformOwner owner = {.platform = &platform, .owner = 1, .generation = 1, .phase = FX_OWNER_RUNNING};
static FxPlatformOwner other = {.platform = &platform, .owner = 2, .generation = 1, .phase = FX_OWNER_RUNNING};
static FxServiceReply reply;
static FxResult invoke(FxPlatformOwner *o, uint64_t *cookie, uint32_t command, const void *data, uint32_t bytes) {
    FxServiceRequest q = {.bytes = bytes}; q.arg[2] = command;
    if (bytes) memcpy(q.data, data, bytes);
    return fx_nor_redirect_resource(&registry, &port, FX_RESOURCE_CALL, o, 17, cookie, &q, &reply);
}
static void attach(FxPlatformOwner *o, uint64_t *cookie) {
    assert(fx_nor_redirect_resource(&registry, &port, FX_RESOURCE_ATTACH, o, 17, cookie, NULL, NULL) == FX_OK);
}
static void detach(FxPlatformOwner *o, uint64_t *cookie) {
    assert(fx_nor_redirect_resource(&registry, &port, FX_RESOURCE_DETACH, o, 17, cookie, NULL, NULL) == FX_OK);
    assert(!*cookie);
}
static FxNorRedirectSpec spec;
static void upload(FxPlatformOwner *o, uint64_t *cookie) {
    assert(invoke(o, cookie, FX_NOR_REDIRECT_BEGIN, &spec, sizeof(spec)) == FX_OK);
    for (uint32_t offset = 0; offset < spec.bytes;) {
        uint8_t block[FX_SERVICE_BYTES]; uint32_t n = spec.bytes - offset;
        if (n > sizeof(block) - sizeof(FxNorRedirectFeed)) n = sizeof(block) - sizeof(FxNorRedirectFeed);
        FxNorRedirectFeed f = {offset, n}; memcpy(block, &f, sizeof(f)); memcpy(block + sizeof(f), replacement + offset, n);
        assert(invoke(o, cookie, FX_NOR_REDIRECT_FEED, block, n + sizeof(f)) == FX_OK); offset += n;
    }
}
static void verified(FxPlatformOwner *o, uint64_t *cookie) {
    FxResult r; do { r = invoke(o, cookie, FX_NOR_REDIRECT_VERIFY, NULL, 0); } while (r == FX_BUSY);
    assert(r == FX_OK);
}
static uint8_t source_byte(uint64_t address) {
    assert(address >= 0x40000000u && address < 0x40000000u + sizeof(original) + 32u);
    uint64_t at = address - 0x40000000u;
    return at >= 13u && at - 13u < sizeof(original) ? original[at - 13u] : 0x5au;
}
static FxResult dma_source(const FxNorCopyPort *p, uintptr_t address, uint32_t bytes, uint64_t *source, uint32_t *actual) {
    (void)p; *source = address; *actual = bytes; return FX_OK;
}
static uint8_t submit_ddr_cached[4096], submit_ddr_uncached[4096];
static uint32_t submit_calls;
static uint32_t fake_submit(uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    assert(channel == 2u && desc);
    ++submit_calls;
    uint32_t *d = desc;
    d[0] = bytes - 1u; d[1] = (uint32_t)src; d[2] = (uint32_t)dst;
    uint8_t *out = (dst >= UINT64_C(0xa00000000))
        ? (submit_ddr_cached + (dst - UINT64_C(0xa00000000)))
        : (submit_ddr_uncached + (dst - UINT64_C(0x840000000)));
    if (src >= CODE_BASE && src < CODE_BASE + sizeof(original) + 32u) {
        for (uint32_t i = 0u; i < bytes; ++i) out[i] = source_byte(src + i);
    } else {
        memcpy(out, (const void *)(uintptr_t)src, bytes);
    }
    return 0u;
}
static FxResult submit_dest_check(const FxNorCopyPort *p, uintptr_t addr, uint32_t bytes) {
    if (addr >= p->ram_begin && addr < p->ram_end && bytes <= p->ram_end - addr) return FX_OK;
    if (addr >= p->alt_ram_begin && addr < p->alt_ram_end && bytes <= p->alt_ram_end - addr) return FX_OK;
    return FX_CAPABILITY;
}
static const FxNorCopySubmitPort submit_port = {
    .submit = fake_submit,
    .base = {.allocate = alloc, .release = release, .source = dma_source, .destination = submit_dest_check,
             .ram_begin = UINT64_C(0xa00000000), .ram_end = UINT64_C(0xa00001000),
             .alt_ram_begin = UINT64_C(0x840000000), .alt_ram_end = UINT64_C(0x840001000)},
    .solid_begin = CODE_BEGIN, .solid_end = CODE_BASE + sizeof(original) + 32u,
};
static void code_spec(uint32_t offset, uint32_t bytes, uint8_t xor_mask) {
    for (uint32_t i = 0; i < bytes; ++i) replacement[i] = original[offset - 13u + i] ^ xor_mask;
    spec = (FxNorRedirectSpec){.caller = 0, .resource = FX_NOR_REDIRECT_CODE,
        .bytes = bytes, .source_offset = offset, .original_pointer = CODE_BASE + offset};
    digest(original + offset - 13u, bytes, spec.original_sha256);
    digest(replacement, bytes, spec.replacement_sha256);
}

int main(void) {
    for (uint32_t i = 0; i < sizeof(original); ++i) original[i] = (uint8_t)(i * 29u + 7u);
    for (uint32_t p = 0; p < CODE_PAGES; ++p) {
        cpu_present[p] = 1;
        cpu_mapped_pa[p] = CODE_BASE + (uint64_t)p * FX_NOR_CPU_PAGE;
        cpu_attr[p] = 0x12u;
        cpu_mapped_ram[p] = NULL;
    }

    uint64_t a = 0, b = 0, c = 0, ov = 0;
    attach(&owner, &a); attach(&other, &b); attach(&owner, &c); attach(&other, &ov);

    /* Query & DESCRIBE & CODE_INFO */
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_QUERY, NULL, 0) == FX_OK && reply.bytes == sizeof(FxNorRedirectInfo));
    FxNorRedirectInfo qinfo; memcpy(&qinfo, reply.data, sizeof(qinfo));
    assert(qinfo.budget == FX_NOR_REDIRECT_BUDGET);
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_CODE_INFO, NULL, 0) == FX_OK && reply.bytes == sizeof(FxNorRedirectCodeInfo));
    FxNorRedirectCodeInfo cinfo; memcpy(&cinfo, reply.data, sizeof(cinfo));
    assert(cinfo.code_begin == CODE_BEGIN && cinfo.page_bytes == FX_NOR_CPU_PAGE);
    FxNorRedirectIndex idx = {8, 0};
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_DESCRIBE, &idx, sizeof(idx)) == FX_OK);

    /* Reject non-zero caller, wrong resource ID, and protected page 0. */
    code_spec(FX_NOR_CPU_PAGE + 16u, 128u, 0x55); spec.caller = 0x40200004u;
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_BEGIN, &spec, sizeof(spec)) == FX_ARGUMENT);
    code_spec(16u, 64u, 0x55);
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_BEGIN, &spec, sizeof(spec)) == FX_CAPABILITY);

    /* Commit Module A at page1 + 64..320 (inside SOLID resource 8: page1 + 64..576).
     * First verify MMU pool exhaustion pre-check rejects cleanly BEFORE any split. */
    code_spec(FX_NOR_CPU_PAGE + 64u, 256u, 0x55);
    upload(&owner, &a);
    read_busy = 1; assert(invoke(&owner, &a, FX_NOR_REDIRECT_VERIFY, NULL, 0) == FX_BUSY);
    clean_busy = 1; assert(invoke(&owner, &a, FX_NOR_REDIRECT_VERIFY, NULL, 0) == FX_BUSY);
    verified(&owner, &a);
    cpu_free_tables_count = 0u;
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_COMMIT, NULL, 0) == FX_BUDGET);
    assert(cpu_mapped_pa[1] == CODE_BASE + FX_NOR_CPU_PAGE);
    cpu_free_tables_count = 32u;
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_COMMIT, NULL, 0) == FX_OK);
    assert(cpu_mapped_pa[1] != CODE_BASE + FX_NOR_CPU_PAGE && cpu_mapped_ram[1] != NULL);

    /* 1. Transparent SOLID resource 8 override, while SNOR_USER resource 9 stays untouched. */
    uintptr_t r8 = fx_nor_redirect_resolve(&registry, 8u, (uintptr_t)res8_cache);
    assert(r8 != (uintptr_t)res8_cache && (r8 & 63u) == 0u);
    for (uint32_t i = 0; i < 256u; ++i) assert(((const uint8_t *)r8)[i] == (original[FX_NOR_CPU_PAGE + 64u - 13u + i] ^ 0x55u));
    for (uint32_t i = 256u; i < 512u; ++i) assert(((const uint8_t *)r8)[i] == original[FX_NOR_CPU_PAGE + 64u - 13u + i]);
    assert(fx_nor_redirect_resolve(&registry, 9u, (uintptr_t)res9_cache) == (uintptr_t)res9_cache);

    /* 2. Unmodified readback returns true original bytes from orig_page. */
    uint8_t orig_back[256];
    assert(fx_nor_redirect_read_original(&registry, CODE_BASE + FX_NOR_CPU_PAGE + 64u,
           CODE_BASE + FX_NOR_CPU_PAGE + 64u, orig_back, 256u) == FX_OK);
    assert(!memcmp(orig_back, original + FX_NOR_CPU_PAGE + 64u - 13u, 256u));

    /* 3. Multi-module same-4KiB-page composability: Module B patches disjoint bytes on SAME page. */
    code_spec(FX_NOR_CPU_PAGE + 512u, 64u, 0x33);
    upload(&other, &b); verified(&other, &b);
    assert(invoke(&other, &b, FX_NOR_REDIRECT_COMMIT, NULL, 0) == FX_OK);
    for (uint32_t i = 0; i < 256u; ++i) assert(cpu_mapped_ram[1][64u + i] == (original[FX_NOR_CPU_PAGE + 64u - 13u + i] ^ 0x55u));
    for (uint32_t i = 0; i < 64u; ++i) assert(cpu_mapped_ram[1][512u + i] == (original[FX_NOR_CPU_PAGE + 512u - 13u + i] ^ 0x33u));
    uintptr_t r8_ab = fx_nor_redirect_resolve(&registry, 8u, (uintptr_t)res8_cache);
    assert(r8_ab != r8 && r8_ab != (uintptr_t)res8_cache);
    for (uint32_t i = 0; i < 256u; ++i) assert(((const uint8_t *)r8_ab)[i] == (original[FX_NOR_CPU_PAGE + 64u - 13u + i] ^ 0x55u));
    for (uint32_t i = 448u; i < 512u; ++i) assert(((const uint8_t *)r8_ab)[i] == (original[FX_NOR_CPU_PAGE + 64u - 13u + i] ^ 0x33u));

    /* 4. Overlapping byte span rejected cleanly with FX_BUSY. */
    code_spec(FX_NOR_CPU_PAGE + 128u, 64u, 0x77);
    upload(&other, &ov); verified(&other, &ov);
    assert(invoke(&other, &ov, FX_NOR_REDIRECT_COMMIT, NULL, 0) == FX_BUSY);
    detach(&other, &ov);

    /* 5. Unified DMA copy_submit sees BOTH A and B across cached & uncached DDR aliases. */
    uint32_t lin_desc[18] = {0}; lin_desc[3] = 3u; lin_desc[4] = 0xfu;
    submit_calls = 0;
    assert(fx_nor_redirect_copy_submit(&registry, &submit_port, 2u, UINT64_C(0xa00000000),
           CODE_BASE + FX_NOR_CPU_PAGE, 700u, lin_desc) == 0u);
    assert(submit_calls == 5u);
    for (uint32_t i = 0; i < 700u; ++i) {
        uint8_t expect = source_byte(CODE_BASE + FX_NOR_CPU_PAGE + i);
        if (i >= 64u && i < 320u) expect ^= 0x55u;
        else if (i >= 512u && i < 576u) expect ^= 0x33u;
        assert(submit_ddr_cached[i] == expect);
    }
    assert(fx_nor_redirect_copy_submit(&registry, &submit_port, 2u, UINT64_C(0x840000000),
           CODE_BASE + FX_NOR_CPU_PAGE + 64u, 256u, lin_desc) == 0u);
    for (uint32_t i = 0; i < 256u; ++i)
        assert(submit_ddr_uncached[i] == (original[FX_NOR_CPU_PAGE + 64u - 13u + i] ^ 0x55u));

    /* 6. Clean rollback on map failure leaves page untouched. */
    code_spec(FX_NOR_CPU_PAGE * 2u + 32u, 64u, 0x99);
    upload(&owner, &c); verified(&owner, &c);
    cpu_fail_map_once = 1;
    assert(invoke(&owner, &c, FX_NOR_REDIRECT_COMMIT, NULL, 0) == FX_IO);
    assert(cpu_mapped_pa[2] == CODE_BASE + 2u * FX_NOR_CPU_PAGE);
    detach(&owner, &c);

    /* 8. Restore A keeps B active; restore B returns page1 & resource 8 to original! */
    assert(invoke(&owner, &a, FX_NOR_REDIRECT_RESTORE, NULL, 0) == FX_OK);
    for (uint32_t i = 0; i < 256u; ++i) assert(cpu_mapped_ram[1][64u + i] == original[FX_NOR_CPU_PAGE + 64u - 13u + i]);
    for (uint32_t i = 0; i < 64u; ++i) assert(cpu_mapped_ram[1][512u + i] == (original[FX_NOR_CPU_PAGE + 512u - 13u + i] ^ 0x33u));
    detach(&owner, &a);
    assert(invoke(&other, &b, FX_NOR_REDIRECT_RESTORE, NULL, 0) == FX_OK);
    assert(cpu_mapped_pa[1] == CODE_BASE + FX_NOR_CPU_PAGE);
    assert(fx_nor_redirect_resolve(&registry, 8u, (uintptr_t)res8_cache) == (uintptr_t)res8_cache);
    detach(&other, &b);

    /* 9. 4 KiB page-rounded route guard: any byte on page 3 (sharing route_site at +0x100)
     * is rejected with FX_CAPABILITY; clean page 4 + 0x200 is allowed! */
    uint64_t d = 0, snor = 0;
    attach(&owner, &d); attach(&other, &snor);
    code_spec(3u * FX_NOR_CPU_PAGE + 0x100u, 16u, 0xaa);
    assert(invoke(&owner, &d, FX_NOR_REDIRECT_BEGIN, &spec, sizeof(spec)) == FX_CAPABILITY);
    code_spec(3u * FX_NOR_CPU_PAGE + 0x200u, 32u, 0xaa);
    assert(invoke(&owner, &d, FX_NOR_REDIRECT_BEGIN, &spec, sizeof(spec)) == FX_CAPABILITY);
    code_spec(4u * FX_NOR_CPU_PAGE + 0x200u, 32u, 0xaa);
    upload(&owner, &d); verified(&owner, &d);
    assert(invoke(&owner, &d, FX_NOR_REDIRECT_COMMIT, NULL, 0) == FX_OK);
    assert(cpu_mapped_ram[4][0x200u] == (original[4u * FX_NOR_CPU_PAGE + 0x200u - 13u] ^ 0xaau));
    detach(&owner, &d);
    assert(cpu_mapped_pa[4] == CODE_BASE + 4u * FX_NOR_CPU_PAGE);

    /* 10. Reject straddling SOLID/SNOR_USER boundary; allow SNOR_USER resource 9 with 0 MMU tx + latched CAS! */
    atomic_store(&latched_res9_ptr, (uintptr_t)res9_cache);
    code_spec(CODE_PAGES * FX_NOR_CPU_PAGE - 16u, 32u, 0x44);
    assert(invoke(&other, &snor, FX_NOR_REDIRECT_BEGIN, &spec, sizeof(spec)) == FX_CAPABILITY);
    int tx_before = cpu_tx_calls;
    code_spec(8u * FX_NOR_CPU_PAGE + 32u, 128u, 0x66);
    upload(&other, &snor); verified(&other, &snor);
    assert(invoke(&other, &snor, FX_NOR_REDIRECT_COMMIT, NULL, 0) == FX_OK);
    assert(cpu_tx_calls == tx_before);
    uintptr_t r9 = fx_nor_redirect_resolve(&registry, 9u, (uintptr_t)res9_cache);
    assert(r9 != (uintptr_t)res9_cache && (r9 & 63u) == 0u);
    assert(atomic_load(&latched_res9_ptr) == r9);
    for (uint32_t i = 0; i < 32u; ++i) assert(((const uint8_t *)r9)[i] == original[8u * FX_NOR_CPU_PAGE - 13u + i]);
    for (uint32_t i = 32u; i < 160u; ++i) assert(((const uint8_t *)r9)[i] == (original[8u * FX_NOR_CPU_PAGE - 13u + i] ^ 0x66u));
    assert(fx_nor_redirect_copy_submit(&registry, &submit_port, 2u, UINT64_C(0xa00000000),
           CODE_BASE + 8u * FX_NOR_CPU_PAGE, 256u, lin_desc) == 0u);
    for (uint32_t i = 32u; i < 160u; ++i)
        assert(submit_ddr_cached[i] == (original[8u * FX_NOR_CPU_PAGE - 13u + i] ^ 0x66u));
    assert(invoke(&other, &snor, FX_NOR_REDIRECT_RESTORE, NULL, 0) == FX_OK);
    assert(cpu_tx_calls == tx_before);
    assert(fx_nor_redirect_resolve(&registry, 9u, (uintptr_t)res9_cache) == (uintptr_t)res9_cache);
    assert(atomic_load(&latched_res9_ptr) == (uintptr_t)res9_cache);
    detach(&other, &snor);
    return 0;
}
