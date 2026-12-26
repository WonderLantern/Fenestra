#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS 1
#endif
#include "fenestra_platform.h"
#include "fenestra_extensions.h"
#include "fenestra_module.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_machine.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }

#define CODE_PAGES 8u
#define TOTAL_PAGES 80u
#define CODE_BASE UINT64_C(0x40000000)
#define CODE_BEGIN (CODE_BASE + FX_NOR_CPU_PAGE)
#define CODE_END (CODE_BASE + (uint64_t)CODE_PAGES * FX_NOR_CPU_PAGE)
#define NOR_END (CODE_BASE + (uint64_t)TOTAL_PAGES * FX_NOR_CPU_PAGE)

static char card_root[512];
static FILE *open_fds[16];
static uint8_t nor_image[TOTAL_PAGES * FX_NOR_CPU_PAGE];
static uint8_t res4_cache[512], res9_cache[512];
static _Atomic uintptr_t latched_szin_ptr;
static int cpu_tx_calls;
static unsigned word_read_calls, bulk_read_calls;
static uint64_t cpu_mapped_pa[CODE_PAGES];
static uint8_t *cpu_mapped_ram[CODE_PAGES];
static uint32_t cpu_attr[CODE_PAGES];
static int cpu_present[CODE_PAGES];
static uintptr_t last_phys_ram;
static uint64_t last_phys_pa;
static FxNorRedirectRegistry registry;

static void *test_alloc(uint32_t n, uint32_t flags) { assert(!flags); return malloc(n); }
static void test_free(void *p) { free(p); }

static int32_t mock_card_open(const char *path, uint32_t mode, uint32_t flags) {
    assert(mode == 0u && flags == 0u);
    assert(strncmp(path, "A:\\FENESTRA\\", 12u) == 0);
    char host_path[768];
    snprintf(host_path, sizeof(host_path), "%s/%s", card_root, path + 12u);
    for (char *p = host_path; *p; ++p) if (*p == '\\') *p = '/';
    FILE *f = fopen(host_path, "rb");
    if (!f) return (int32_t)UINT32_C(0x80000010);
    for (int32_t i = 0; i < 16; ++i) {
        if (!open_fds[i]) { open_fds[i] = f; return i; }
    }
    fclose(f);
    return -1;
}
static uint32_t mock_card_read(int32_t fd, void *buf, uint32_t bytes, uint32_t *actual) {
    if (fd < 0 || fd >= 16 || !open_fds[fd]) return 1u;
    size_t got = fread(buf, 1u, bytes, open_fds[fd]);
    *actual = (uint32_t)got;
    return ferror(open_fds[fd]) ? 1u : 0u;
}
static uint32_t mock_card_close(int32_t fd) {
    if (fd < 0 || fd >= 16 || !open_fds[fd]) return 1u;
    int rc = fclose(open_fds[fd]);
    open_fds[fd] = NULL;
    return rc ? 1u : 0u;
}

static FxResult read_words(void *ctx, uint64_t mapped, uint64_t physical, uint32_t *out, uint32_t count) {
    (void)ctx;
    assert(mapped == physical && mapped >= CODE_BASE && mapped + 4u * count <= NOR_END && count <= 64u);
    ++word_read_calls;
    memcpy(out, nor_image + (mapped - CODE_BASE), 4u * count);
    return FX_OK;
}
static FxResult read_bulk(const void *ctx, uint64_t offset, void *out, uint32_t bytes, uint32_t *actual) {
    (void)ctx;
    assert(bytes > 0u && bytes <= 65536u && offset + bytes <= sizeof(nor_image) && actual != NULL);
    ++bulk_read_calls;
    memcpy(out, nor_image + offset, bytes);
    *actual = bytes;
    return FX_OK;
}
static uint32_t describe_res(uint32_t id, FxNorResourceInfo *info) {
    if (id == 4u) {
        *info = (FxNorResourceInfo){(uintptr_t)res4_cache, CODE_BASE + FX_NOR_CPU_PAGE, 32u,
                                    sizeof(res4_cache), FX_NOR_CPU_PAGE, 0u};
        return 1u;
    }
    if (id == 9u) {
        *info = (FxNorResourceInfo){(uintptr_t)res9_cache, CODE_END, 64u,
                                    sizeof(res9_cache), 2u * FX_NOR_CPU_PAGE, 0u};
        return 1u;
    }
    return 0u;
}
static FxResult cpu_roots(void *ctx, uint64_t *out, uint32_t cap, uint32_t *req) {
    (void)ctx; *req = 1u;
    if (cap < 1u) return FX_BUDGET;
    if (!out) return FX_ARGUMENT;
    out[0] = UINT64_C(0xa08000000);
    return FX_OK;
}
static FxResult cpu_query(void *ctx, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)ctx; (void)root;
    if (va < CODE_BASE || va >= CODE_END || (va & 4095u)) return FX_IO;
    uint32_t idx = (uint32_t)((va - CODE_BASE) / FX_NOR_CPU_PAGE);
    if (!cpu_present[idx]) return FX_EMPTY;
    *pa = cpu_mapped_pa[idx]; *attr = cpu_attr[idx];
    return FX_OK;
}
static FxResult cpu_read(void *ctx, uint64_t va, void *dst, uint32_t bytes) {
    (void)ctx;
    assert(va >= CODE_BASE && va + bytes <= CODE_END);
    memcpy(dst, nor_image + (va - CODE_BASE), bytes);
    return FX_OK;
}
static FxResult cpu_physical(void *ctx, uintptr_t ram, uint64_t *pa) {
    (void)ctx; assert((ram & 4095u) == 0u);
    *pa = UINT64_C(0xa20000000) + (uint64_t)(ram & UINT64_C(0x0fffffff));
    last_phys_ram = ram; last_phys_pa = *pa;
    return FX_OK;
}
static FxResult cpu_unmap(void *ctx, uint64_t root, uint64_t va) {
    (void)ctx; (void)root;
    uint32_t idx = (uint32_t)((va - CODE_BASE) / FX_NOR_CPU_PAGE);
    assert(cpu_present[idx]);
    cpu_present[idx] = 0; cpu_mapped_pa[idx] = 0; cpu_mapped_ram[idx] = NULL;
    return FX_OK;
}
static FxResult cpu_map(void *ctx, uint64_t root, uint64_t va, uint64_t pa, uint32_t attr) {
    (void)ctx; (void)root;
    uint32_t idx = (uint32_t)((va - CODE_BASE) / FX_NOR_CPU_PAGE);
    assert(!cpu_present[idx]);
    cpu_present[idx] = 1; cpu_mapped_pa[idx] = pa; cpu_attr[idx] = attr;
    cpu_mapped_ram[idx] = (pa == last_phys_pa) ? (uint8_t *)last_phys_ram : NULL;
    return FX_OK;
}
static FxResult cpu_sync(void *ctx, uintptr_t ram, uint32_t bytes, uint32_t insn) {
    (void)ctx; (void)ram; (void)bytes; (void)insn; return FX_OK;
}
static FxResult cpu_snap(void *ctx, FxResult (*body)(void *), void *arg) { (void)ctx; return body(arg); }
static FxResult cpu_tx(void *ctx, FxResult (*body)(void *), void *arg) { (void)ctx; ++cpu_tx_calls; return body(arg); }
static FxResult cpu_target(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    return (va >= CODE_BEGIN && va + bytes <= CODE_END) ? FX_OK : FX_CAPABILITY;
}
static uint32_t cpu_free_tables(void *ctx) { (void)ctx; return 32u; }
static FxNorCpuPort make_cpu(const void *ctx) {
    return (FxNorCpuPort){.context = (void *)ctx, .roots = cpu_roots, .query = cpu_query,
        .read = cpu_read, .physical = cpu_physical, .unmap = cpu_unmap, .map = cpu_map,
        .sync = cpu_sync, .snapshot = cpu_snap, .transaction = cpu_tx,
        .target = cpu_target, .free_tables = cpu_free_tables};
}

static const FxNorWindow nor_window = {
    {CODE_BASE, CODE_BASE, 0u, (uint64_t)TOTAL_PAGES * FX_NOR_CPU_PAGE},
    {NULL, read_words}
};
static const FxNorLatchedSlot latched_slots[] = {
    {9u, 0u, (uintptr_t)&latched_szin_ptr},
};
static const FxNorRedirectPort redirect_port = {
    .window = &nor_window, .describe = describe_res, .max_resource = 16u,
    .cpu_port = make_cpu, .cpu_context = &redirect_port,
    .code_begin = CODE_BEGIN, .code_end = CODE_END,
    .latched_slots = latched_slots, .latched_count = 1u,
    .bulk_read = read_bulk, .bulk_context = &nor_window,
};

static FxResult nor_provider(void *ctx, uint32_t op, const FxNamedBinding *b,
    FxPlatformOwner *owner, uint64_t token, uint64_t *cookie,
    const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)b;
    return fx_nor_redirect_resource(&registry, &redirect_port, op, owner, token, cookie, q, a);
}
static FxResult platform_resource(void *ctx, uint32_t op, const FxNamedBinding *b,
    FxPlatformOwner *owner, uint64_t token, uint64_t *cookie,
    const FxServiceRequest *q, FxServiceReply *a) {
    typedef FxResult (*Fn)(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *,
                           const FxServiceRequest *, FxServiceReply *);
    assert(b && (b->flags & FX_BIND_PROVIDER));
    return ((Fn)(uintptr_t)b->address)(ctx, op, b, owner, token, cookie, q, a);
}
static FxResult platform_cache(void *ctx, uint64_t addr, uint32_t bytes, uint32_t op) {
    (void)ctx; assert(addr && bytes && op == FX_MACHINE_CLEAN); return FX_OK;
}

static const FxNamedBinding plat_bindings[] = {
    {"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)test_alloc, {0}},
    {"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)test_free, {0}},
    {"camera.card.open", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)mock_card_open, {0}},
    {"camera.card.read", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)mock_card_read, {0}},
    {"camera.card.close", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)mock_card_close, {0}},
    {"camera.nor.redirect", FX_BIND_DEVICE, FX_CALL_DEVICE, 1u, FX_BIND_PROVIDER, FX_SDK_BINDING | FX_SDK_NATIVE,
     0u, (uintptr_t)nor_provider, {0}},
};
static FxPlatform plat = {
    .abi = FX_PLATFORM_ABI,
    .count = sizeof(plat_bindings) / sizeof(plat_bindings[0]),
    .model = "TestCam",
    .firmware = "TestFW",
    .bindings = plat_bindings,
    .io = {.resource = platform_resource, .cache = platform_cache},
};

static uint8_t ddr_buf[4096];
static uint32_t fake_dma_submit(uint32_t ch, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    (void)ch; (void)desc;
    uint8_t *out = ddr_buf + (dst - UINT64_C(0xa00000000));
    if (src >= CODE_BASE && src < NOR_END) memcpy(out, nor_image + (src - CODE_BASE), bytes);
    else memcpy(out, (const void *)(uintptr_t)src, bytes);
    return 0u;
}
static FxResult dma_src(const FxNorCopyPort *p, uintptr_t addr, uint32_t bytes, uint64_t *out, uint32_t *actual) {
    (void)p; *out = addr; *actual = bytes; return FX_OK;
}
static FxResult dma_dst(const FxNorCopyPort *p, uintptr_t addr, uint32_t bytes) {
    return (addr >= p->ram_begin && addr < p->ram_end && bytes <= p->ram_end - addr) ? FX_OK : FX_CAPABILITY;
}
static const FxNorCopySubmitPort dma_port = {
    .submit = fake_dma_submit,
    .base = {.allocate = test_alloc, .release = test_free, .source = dma_src, .destination = dma_dst,
             .ram_begin = UINT64_C(0xa00000000), .ram_end = UINT64_C(0xa00001000)},
    .solid_begin = CODE_BEGIN, .solid_end = NOR_END,
};

static uint8_t *read_file_all(const char *path, uint32_t *out_bytes) {
    FILE *f = fopen(path, "rb");
    assert(f != NULL);
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    assert(n > 0);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc((size_t)n);
    assert(buf && fread(buf, 1, (size_t)n, f) == (size_t)n);
    fclose(f);
    *out_bytes = (uint32_t)n;
    return buf;
}

static FxResult load_and_bind(const char *wlm_path, const uint8_t mod_fw[32],
    FxPlatformOwner *owner, uint32_t owner_id, FxModule *mod, uint8_t **image_out) {
    uint32_t pkg_bytes = 0u;
    uint8_t *pkg = read_file_all(wlm_path, &pkg_bytes);
    uint8_t pkg_sha[32];
    fx_sha256(pkg, pkg_bytes, pkg_sha);
    assert(fx_module_inspect(pkg, pkg_bytes, mod_fw, FX_SDK_CAPS, FX_MODULE_MEMORY_LIMIT, mod) == FX_OK);
    assert((mod->required_capabilities & FX_SDK_QUERY) == FX_SDK_QUERY);
    uint8_t *raw = calloc(1u, mod->bytes + 4096u);
    assert(raw != NULL);
    uint8_t *img = (uint8_t *)(((uintptr_t)raw + 4095u) & ~(uintptr_t)4095u);
    assert(fx_module_prepare(pkg, pkg_bytes, pkg_sha, mod_fw, FX_SDK_CAPS, img, mod->bytes, mod) == FX_OK);
    free(pkg);
    assert(fx_platform_init(owner, &plat, owner_id, 1u, FX_SDK_CAPS) == FX_OK);
    FxResult r = fx_platform_bind_module(owner, mod, img, mod->bytes);
    *image_out = raw;
    return r;
}

int main(int argc, char **argv) {
    /* argv[1]=card_root, argv[2]=nor_bin, argv[3]=wlm_a, argv[4]=wlm_b,
     * argv[5]=wlm_conflict, argv[6]=wlm_bad_pin, argv[7]=wlm_bad_orig,
     * argv[8]=wlm_opt_missing, argv[9]=wlm_wrong_fw, argv[10]=wlm_szin,
     * argv[11]=wlm_many1024, argv[12]=wlm_bulk200k, argv[13]=wlm_noorig200k */
    assert(argc == 14);
    snprintf(card_root, sizeof(card_root), "%s", argv[1]);
    uint32_t nor_len = 0u;
    uint8_t *nor_disk = read_file_all(argv[2], &nor_len);
    assert(nor_len == sizeof(nor_image));
    memcpy(nor_image, nor_disk, sizeof(nor_image));
    free(nor_disk);
    memcpy(res4_cache, nor_image + FX_NOR_CPU_PAGE + 32u, sizeof(res4_cache));
    memcpy(res9_cache, nor_image + CODE_PAGES * FX_NOR_CPU_PAGE + 64u, sizeof(res9_cache));
    atomic_store(&latched_szin_ptr, (uintptr_t)res9_cache);
    fx_sha256(nor_image, sizeof(nor_image), plat.identity);
    memcpy(plat.module_identity, plat.identity, 32u);
    for (uint32_t p = 0u; p < CODE_PAGES; ++p) {
        cpu_present[p] = 1;
        cpu_mapped_pa[p] = CODE_BASE + (uint64_t)p * FX_NOR_CPU_PAGE;
        cpu_attr[p] = 0x12u;
    }

    /* 1. Bind Module A (.wlm declaring external mods/a.nor with pinned SHA-256). */
    FxPlatformOwner owner_a = {0}, owner_b = {0}, owner_c = {0};
    FxPlatformOwner owner_pin = {0}, owner_orig = {0}, owner_opt = {0}, owner_fw = {0};
    FxModule mod_a = {0}, mod_b = {0}, mod_c = {0}, mod_pin = {0}, mod_orig = {0}, mod_opt = {0}, mod_fw = {0};
    uint8_t *img_a = NULL, *img_b = NULL, *img_c = NULL, *img_pin = NULL, *img_orig = NULL, *img_opt = NULL, *img_fw = NULL;
    assert(load_and_bind(argv[3], plat.module_identity, &owner_a, 1u, &mod_a, &img_a) == FX_OK);
    assert(owner_a.nor_auto_cookie != 0u);
    assert(cpu_mapped_pa[1] != CODE_BASE + FX_NOR_CPU_PAGE && cpu_mapped_ram[1] != NULL);
    for (uint32_t i = 0u; i < 16u; ++i) assert(cpu_mapped_ram[1][48u + i] == 0xaau);

    /* Transition Module A to FX_OWNER_FINISHED: overlay stays active! */
    FxServiceRequest req = {.operation = FX_S_LIFECYCLE};
    FxServiceReply rep = {0};
    req.arg[0] = FX_LIFE_CONFIGURE; req.arg[1] = FX_MODULE_APP;
    assert(fx_platform_dispatch(&owner_a, &req, &rep) == FX_OK);
    req.arg[0] = FX_LIFE_FINISH; req.arg[1] = 0u;
    assert(fx_platform_dispatch(&owner_a, &req, &rep) == FX_OK);
    assert(owner_a.phase == FX_OWNER_FINISHED);

    /* Verify transparent visibility via resource 4 AND copy_submit DMA while FINISHED. */
    uintptr_t r4 = fx_nor_redirect_resolve(&registry, 4u, (uintptr_t)res4_cache);
    assert(r4 != (uintptr_t)res4_cache);
    for (uint32_t i = 0u; i < 16u; ++i) assert(((const uint8_t *)r4)[16u + i] == 0xaau);
    uint32_t lin_desc[18] = {0}; lin_desc[3] = 3u; lin_desc[4] = 0xfu;
    assert(fx_nor_redirect_copy_submit(&registry, &dma_port, 0u, UINT64_C(0xa00000000),
           CODE_BASE + FX_NOR_CPU_PAGE, 256u, lin_desc) == 0u);
    for (uint32_t i = 0u; i < 16u; ++i) assert(ddr_buf[48u + i] == 0xaau);

    /* 2. Bind Module B (external b.nor patching disjoint bytes on SAME 4 KiB page). */
    assert(load_and_bind(argv[4], plat.module_identity, &owner_b, 2u, &mod_b, &img_b) == FX_OK);
    for (uint32_t i = 0u; i < 16u; ++i) assert(cpu_mapped_ram[1][48u + i] == 0xaau);
    for (uint32_t i = 0u; i < 16u; ++i) assert(cpu_mapped_ram[1][96u + i] == 0xbbu);
    r4 = fx_nor_redirect_resolve(&registry, 4u, (uintptr_t)res4_cache);
    for (uint32_t i = 0u; i < 16u; ++i) assert(((const uint8_t *)r4)[16u + i] == 0xaau);
    for (uint32_t i = 0u; i < 16u; ++i) assert(((const uint8_t *)r4)[64u + i] == 0xbbu);

    /* 3. Overlap conflict rejected cleanly with FX_BUSY. */
    assert(load_and_bind(argv[5], plat.module_identity, &owner_c, 3u, &mod_c, &img_c) == FX_BUSY);
    assert(owner_c.nor_auto_cookie == 0u && owner_c.module_image == NULL);

    /* 4. Pinned SHA-256 mismatch rejected cleanly with FX_INTEGRITY. */
    assert(load_and_bind(argv[6], plat.module_identity, &owner_pin, 4u, &mod_pin, &img_pin) == FX_INTEGRITY);
    assert(owner_pin.nor_auto_cookie == 0u);

    /* 5. Original NOR bytes mismatch rejected cleanly with FX_INTEGRITY. */
    assert(load_and_bind(argv[7], plat.module_identity, &owner_orig, 5u, &mod_orig, &img_orig) == FX_INTEGRITY);
    assert(owner_orig.nor_auto_cookie == 0u);

    /* 6. Optional missing .nor file succeeds with zero spans! */
    assert(load_and_bind(argv[8], plat.module_identity, &owner_opt, 6u, &mod_opt, &img_opt) == FX_OK);
    assert(owner_opt.nor_auto_cookie == 0u);

    /* 7. Wrong target_sha256 in .nor file rejected cleanly with FX_CAPABILITY. */
    assert(load_and_bind(argv[9], plat.module_identity, &owner_fw, 7u, &mod_fw, &img_fw) == FX_CAPABILITY);
    assert(owner_fw.nor_auto_cookie == 0u);

    /* 8. Unmodified readback still returns true original NOR bytes. */
    uint8_t orig_check[16];
    assert(fx_nor_redirect_read_original(&registry, CODE_BASE + FX_NOR_CPU_PAGE + 48u,
           CODE_BASE + FX_NOR_CPU_PAGE + 48u, orig_check, 16u) == FX_OK);
    assert(!memcmp(orig_check, nor_image + FX_NOR_CPU_PAGE + 48u, 16u));

    /* 9. Clean stop of Module A restores A while keeping B live; stop B restores page & res4. */
    assert(fx_platform_stop(&owner_a, 0u) == FX_OK);
    assert(owner_a.nor_auto_cookie == 0u);
    for (uint32_t i = 0u; i < 16u; ++i) assert(cpu_mapped_ram[1][48u + i] == nor_image[FX_NOR_CPU_PAGE + 48u + i]);
    for (uint32_t i = 0u; i < 16u; ++i) assert(cpu_mapped_ram[1][96u + i] == 0xbbu);
    assert(fx_platform_stop(&owner_b, 0u) == FX_OK);
    assert(cpu_mapped_pa[1] == CODE_BASE + FX_NOR_CPU_PAGE);
    assert(fx_nor_redirect_resolve(&registry, 4u, (uintptr_t)res4_cache) == (uintptr_t)res4_cache);

    /* 10. Pure SNOR_USER (.nor over CMOS SZIN resource 9): 0 MMU transactions + latched TABLE_POINTER CAS! */
    FxPlatformOwner owner_szin = {0};
    FxModule mod_szin = {0};
    uint8_t *img_szin = NULL;
    int tx_before = cpu_tx_calls;
    assert(load_and_bind(argv[10], plat.module_identity, &owner_szin, 8u, &mod_szin, &img_szin) == FX_OK);
    assert(cpu_tx_calls == tx_before);
    uintptr_t r9 = fx_nor_redirect_resolve(&registry, 9u, (uintptr_t)res9_cache);
    assert(r9 != (uintptr_t)res9_cache && atomic_load(&latched_szin_ptr) == r9);
    for (uint32_t i = 0u; i < 24u; ++i) assert(((const uint8_t *)r9)[16u + i] == 0x77u);
    assert(fx_nor_redirect_copy_submit(&registry, &dma_port, 0u, UINT64_C(0xa00000000),
           CODE_END + 64u, 64u, lin_desc) == 0u);
    for (uint32_t i = 0u; i < 24u; ++i) assert(ddr_buf[16u + i] == 0x77u);
    assert(fx_platform_stop(&owner_szin, 0u) == FX_OK);
    assert(cpu_tx_calls == tx_before);
    assert(fx_nor_redirect_resolve(&registry, 9u, (uintptr_t)res9_cache) == (uintptr_t)res9_cache);
    assert(atomic_load(&latched_szin_ptr) == (uintptr_t)res9_cache);

    /* 11. 1,024-span O(log N) flat sorted span table: first, middle, last, multi-span, and gap queries. */
    FxPlatformOwner owner_many = {0};
    FxModule mod_many = {0};
    uint8_t *img_many = NULL;
    assert(load_and_bind(argv[11], plat.module_identity, &owner_many, 9u, &mod_many, &img_many) == FX_OK);
    uint64_t many_base = CODE_BASE + 10u * FX_NOR_CPU_PAGE;
    /* First span (i=0), middle span (i=511), last span (i=1023) */
    uint32_t probe_indices[3] = {0u, 511u, 1023u};
    for (uint32_t k = 0u; k < 3u; ++k) {
        uint32_t idx = probe_indices[k];
        uint64_t span_va = many_base + (uint64_t)idx * 32u;
        memset(ddr_buf, 0, 64u);
        assert(fx_nor_redirect_copy_submit(&registry, &dma_port, 0u, UINT64_C(0xa00000000),
               span_va, 32u, lin_desc) == 0u);
        uint8_t tag = (uint8_t)((idx * 17u + 0x41u) & 0xffu);
        for (uint32_t b = 0u; b < 8u; ++b) assert(ddr_buf[b] == tag);
        for (uint32_t b = 8u; b < 32u; ++b)
            assert(ddr_buf[b] == nor_image[(span_va - CODE_BASE) + b]);
    }
    /* Multi-span window covering spans 100..107 (256 bytes) */
    memset(ddr_buf, 0, 256u);
    assert(fx_nor_redirect_copy_submit(&registry, &dma_port, 0u, UINT64_C(0xa00000000),
           many_base + 100u * 32u, 256u, lin_desc) == 0u);
    for (uint32_t s = 0u; s < 8u; ++s) {
        uint32_t idx = 100u + s;
        uint8_t tag = (uint8_t)((idx * 17u + 0x41u) & 0xffu);
        for (uint32_t b = 0u; b < 8u; ++b) assert(ddr_buf[s * 32u + b] == tag);
        for (uint32_t b = 8u; b < 32u; ++b)
            assert(ddr_buf[s * 32u + b] == nor_image[(many_base - CODE_BASE) + idx * 32u + b]);
    }
    /* Pure gap between span 200 and span 201 (offset +8..+24) */
    assert(fx_nor_redirect_copy_submit(&registry, &dma_port, 0u, UINT64_C(0xa00000000),
           many_base + 200u * 32u + 8u, 16u, lin_desc) == 0u);
    assert(!memcmp(ddr_buf, nor_image + (many_base - CODE_BASE) + 200u * 32u + 8u, 16u));
    assert(fx_platform_stop(&owner_many, 0u) == FX_OK);

    /* 12. 200 KiB SNOR_USER span with orig_sha uses 64 KiB bulk_read (4 calls instead of 800 word reads). */
    FxPlatformOwner owner_bulk = {0};
    FxModule mod_bulk = {0};
    uint8_t *img_bulk = NULL;
    word_read_calls = 0u; bulk_read_calls = 0u;
    assert(load_and_bind(argv[12], plat.module_identity, &owner_bulk, 10u, &mod_bulk, &img_bulk) == FX_OK);
    assert(bulk_read_calls == 4u && word_read_calls == 0u);
    assert(fx_nor_redirect_copy_submit(&registry, &dma_port, 0u, UINT64_C(0xa00000000),
           CODE_BASE + 20u * FX_NOR_CPU_PAGE + 190u * 1024u, 256u, lin_desc) == 0u);
    for (uint32_t i = 0u; i < 256u; ++i) assert(ddr_buf[i] == 0x5cu);
    assert(fx_platform_stop(&owner_bulk, 0u) == FX_OK);

    /* 13. 200 KiB SNOR_USER span generated with --no-orig-sha performs 0 original NOR reads on load. */
    FxPlatformOwner owner_noorig = {0};
    FxModule mod_noorig = {0};
    uint8_t *img_noorig = NULL;
    word_read_calls = 0u; bulk_read_calls = 0u;
    assert(load_and_bind(argv[13], plat.module_identity, &owner_noorig, 11u, &mod_noorig, &img_noorig) == FX_OK);
    assert(bulk_read_calls == 0u && word_read_calls == 0u);
    assert(fx_nor_redirect_copy_submit(&registry, &dma_port, 0u, UINT64_C(0xa00000000),
           CODE_BASE + 20u * FX_NOR_CPU_PAGE + 190u * 1024u, 256u, lin_desc) == 0u);
    for (uint32_t i = 0u; i < 256u; ++i) assert(ddr_buf[i] == 0xa3u);
    assert(fx_platform_stop(&owner_noorig, 0u) == FX_OK);

    free(img_a); free(img_b); free(img_c); free(img_pin); free(img_orig); free(img_opt); free(img_fw); free(img_szin);
    free(img_many); free(img_bulk); free(img_noorig);
    return 0;
}
