#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS 1
#endif
#include "fenestra_module.h"
#include "fenestra_services.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char *name;
    const char *host_path;
    uint64_t bytes;
} FakeEntry;

typedef struct {
    const FakeEntry *entries;
    uint32_t count;
    uint32_t cursor;
    int opened;
} FakeDir;

static void *idx_alloc(void *ctx, uint32_t bytes) {
    (void)ctx;
    return malloc(bytes);
}
static void idx_free(void *ctx, void *ptr) {
    (void)ctx;
    free(ptr);
}

static FxResult fake_open(void *ctx) {
    FakeDir *d = ctx;
    assert(!d->opened);
    d->opened = 1;
    d->cursor = 0u;
    return FX_OK;
}
static FxResult fake_next(void *ctx, FxModuleDirectoryEntry *out) {
    FakeDir *d = ctx;
    assert(d->opened);
    if (d->cursor >= d->count) return FX_EMPTY;
    const FakeEntry *e = &d->entries[d->cursor++];
    memset(out, 0, sizeof(*out));
    strncpy(out->name, e->name, sizeof(out->name) - 1u);
    out->bytes = e->bytes;
    out->attributes = 0u;
    return FX_OK;
}
static FxResult fake_close(void *ctx) {
    FakeDir *d = ctx;
    assert(d->opened);
    d->opened = 0;
    return FX_OK;
}
static FxResult fake_read(void *ctx, const char *file, uint8_t *out, uint32_t cap, uint32_t *bytes) {
    FakeDir *d = ctx;
    *bytes = 0u;
    for (uint32_t i = 0u; i < d->count; ++i) {
        if (strcmp(d->entries[i].name, file) == 0) {
            FILE *f = fopen(d->entries[i].host_path, "rb");
            if (!f) return FX_IO;
            size_t got = fread(out, 1u, cap, f);
            int err = ferror(f);
            fclose(f);
            if (err) return FX_IO;
            *bytes = (uint32_t)got;
            return FX_OK;
        }
    }
    return FX_IO;
}

static uint64_t file_size(const char *path) {
    FILE *f = fopen(path, "rb");
    assert(f != NULL);
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    assert(sz > 0);
    fclose(f);
    return (uint64_t)sz;
}

static void parse_hex32(const char *hex, uint8_t out[32]) {
    assert(strlen(hex) == 64u);
    for (uint32_t i = 0u; i < 32u; ++i) {
        unsigned int byte = 0u;
        int ok = sscanf(hex + i * 2u, "%2x", &byte);
        assert(ok == 1);
        out[i] = (uint8_t)byte;
    }
}

int main(int argc, char **argv) {
    /* argv[1]=zr_id_hex, argv[2]=z9_id_hex,
     * argv[3]=zr_wlm, argv[4]=z9_wlm, argv[5]=portable_wlm,
     * argv[6]=forged_portable_native_wlm, argv[7]=corrupt_local_wlm */
    assert(argc == 8);
    uint8_t zr_id[32], z9_id[32];
    parse_hex32(argv[1], zr_id);
    parse_hex32(argv[2], z9_id);

    FakeEntry shared_card[] = {
        {"zr_mod.wlm", argv[3], file_size(argv[3])},
        {"z9_mod.wlm", argv[4], file_size(argv[4])},
        {"shared_app.wlm", argv[5], file_size(argv[5])},
    };
    uint8_t scratch[16384];
    FxIndexMemory mem = {NULL, idx_alloc, idx_free};

    /* 1. ZR camera discovering shared card sees ONLY zr_mod + shared_app (skips z9_mod cleanly). */
    FakeDir dir_zr = {shared_card, 3u, 0u, 0};
    FxModuleDirectory io_zr = {&dir_zr, fake_open, fake_next, fake_close, fake_read};
    FxModuleInventory inv_zr = {0};
    assert(fx_modules_discover(&io_zr, zr_id, FX_SDK_CAPS, scratch, sizeof(scratch), &inv_zr, mem) == FX_OK);
    assert(inv_zr.count == 2u);
    /* Deterministic lexicographic ordering (SL-11): "shared_app" < "zr_mod". */
    assert(strcmp(inv_zr.entries[0].id, "shared_app") == 0);
    assert(strcmp(inv_zr.entries[1].id, "zr_mod") == 0);
    fx_modules_destroy(&inv_zr);

    /* 2. Z9 camera discovering THE SAME shared card sees ONLY z9_mod + shared_app (skips zr_mod cleanly). */
    FakeDir dir_z9 = {shared_card, 3u, 0u, 0};
    FxModuleDirectory io_z9 = {&dir_z9, fake_open, fake_next, fake_close, fake_read};
    FxModuleInventory inv_z9 = {0};
    assert(fx_modules_discover(&io_z9, z9_id, FX_SDK_CAPS, scratch, sizeof(scratch), &inv_z9, mem) == FX_OK);
    assert(inv_z9.count == 2u);
    assert(strcmp(inv_z9.entries[0].id, "shared_app") == 0);
    assert(strcmp(inv_z9.entries[1].id, "z9_mod") == 0);
    fx_modules_destroy(&inv_z9);

    /* 3. A forged portable module requesting FX_SDK_NATIVE MUST be isolated and NOT admitted (R4-03 / FS-05). */
    FakeEntry forged_card[] = {
        {"shared_app.wlm", argv[5], file_size(argv[5])},
        {"forged_port.wlm", argv[6], file_size(argv[6])},
    };
    FakeDir dir_forged = {forged_card, 2u, 0u, 0};
    FxModuleDirectory io_forged = {&dir_forged, fake_open, fake_next, fake_close, fake_read};
    FxModuleInventory inv_forged = {0};
    assert(fx_modules_discover(&io_forged, zr_id, FX_SDK_CAPS, scratch, sizeof(scratch), &inv_forged, mem) == FX_OK);
    assert(inv_forged.count == 1u);
    assert(strcmp(inv_forged.entries[0].id, "shared_app") == 0);
    fx_modules_destroy(&inv_forged);

    /* 4. A corrupt local module MUST be isolated and NOT block valid siblings (R4-03 / FS-05). */
    FakeEntry corrupt_card[] = {
        {"shared_app.wlm", argv[5], file_size(argv[5])},
        {"corrupt_zr.wlm", argv[7], file_size(argv[7])},
    };
    FakeDir dir_corrupt = {corrupt_card, 2u, 0u, 0};
    FxModuleDirectory io_corrupt = {&dir_corrupt, fake_open, fake_next, fake_close, fake_read};
    FxModuleInventory inv_corrupt = {0};
    assert(fx_modules_discover(&io_corrupt, zr_id, FX_SDK_CAPS, scratch, sizeof(scratch), &inv_corrupt, mem) == FX_OK);
    assert(inv_corrupt.count == 1u);
    assert(strcmp(inv_corrupt.entries[0].id, "shared_app") == 0);
    fx_modules_destroy(&inv_corrupt);

    return 0;
}
