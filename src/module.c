#include "fenestra_module_lifecycle.h"
#include "fenestra_memory.h"
#include "fenestra_sha256.h"

const uint8_t fx_module_portable_identity[32] = FX_MODULE_PORTABLE_IDENTITY_INIT;

int fx_module_is_foreign_target(const uint8_t *package, uint32_t size, const uint8_t firmware[32]) {
    if (!package || !firmware || size < FX_MODULE_HEADER) return 0;
    if (memcmp(package, "FENESTRA", 8u) != 0) return 0;
    uint32_t abi = (uint32_t)package[16] | (uint32_t)package[17] << 8 |
                   (uint32_t)package[18] << 16 | (uint32_t)package[19] << 24;
    uint32_t isa = (uint32_t)package[20] | (uint32_t)package[21] << 8 |
                   (uint32_t)package[22] << 16 | (uint32_t)package[23] << 24;
    if (abi != FX_ABI || isa != FX_ISA_AARCH64) return 0;
    return memcmp(package + 24u, firmware, 32u) != 0 &&
           memcmp(package + 24u, fx_module_portable_identity, 32u) != 0;
}

static uint32_t u32(const uint8_t *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}
static uint64_t u64(const uint8_t *p) { return u32(p) | (uint64_t)u32(p + 4u) << 32; }
static int span(uint32_t offset, uint32_t bytes, uint32_t limit) {
    return offset <= limit && bytes <= limit - offset;
}
static int overlap(uint32_t a, uint32_t an, uint32_t b, uint32_t bn) {
    return (uint64_t)a < (uint64_t)b + bn && (uint64_t)b < (uint64_t)a + an;
}
static int in_segment(const FxModule *module, uint32_t offset, uint32_t bytes,
                      uint32_t permissions, int file_backed) {
    uint32_t i;
    for (i = 0u; i < module->segment_count; ++i) {
        const FxSegment *s = &module->segments[i];
        uint32_t length = file_backed ? s->file_bytes : s->memory_bytes;
        if (offset >= s->image_offset && span(offset - s->image_offset, bytes, length) &&
            (s->flags & permissions) == permissions) return 1;
    }
    return 0;
}

static int header_bytes_valid(uint32_t version, uint32_t header_bytes, uint32_t size) {
    if (header_bytes == FX_MODULE_HEADER) return header_bytes <= size;
    if (version < 2u) return 0;
    return header_bytes >= FX_MODULE_HEADER_EXT_MIN && header_bytes <= FX_MODULE_HEADER_MAX &&
           (header_bytes & 7u) == 0u && header_bytes <= size;
}
static int ext_flags_ok(const uint8_t *hdr, uint32_t header_bytes, uint32_t flags) {
    if (u32(hdr + 140u) != 0u) return 0;
    if ((flags & FX_MODULE_HEADER_FLAG_LIFECYCLE) &&
        (header_bytes < FX_MODULE_HEADER_EXT_LIFECYCLE || u32(hdr + 160u) > FX_MODULE_TIER_DORMANT))
        return 0;
    return 1;
}

FxResult fx_module_preflight_header(const uint8_t header[FX_MODULE_HEADER], uint64_t package_size,
                                    const uint8_t firmware[32], uint64_t caps,
                                    uint32_t *entry_abi_out, int *foreign_out) {
    if (entry_abi_out) *entry_abi_out = UINT32_MAX;
    if (foreign_out) *foreign_out = 0;
    if (!header || !firmware) return FX_ARGUMENT;
    if (package_size <= FX_MODULE_HEADER || package_size > FX_NATIVE_MODULE_PACKAGE_LIMIT) return FX_BOUNDS;
    uint32_t size = (uint32_t)package_size;
    if (memcmp(header, "FENESTRA", 8u) != 0) return FX_BOUNDS;
    uint32_t version = u32(header + 8u);
    uint32_t header_bytes = u32(header + 12u);
    uint32_t entry_abi = fx_module_header_entry(header, FX_MODULE_HEADER);
    if (entry_abi == UINT32_MAX || !header_bytes_valid(version, header_bytes, size) ||
        u32(header + 88u) != size)
        return FX_BOUNDS;
    if (entry_abi_out) *entry_abi_out = entry_abi;
    int portable = (memcmp(header + 24u, fx_module_portable_identity, 32u) == 0);
    if (u32(header + 16u) != FX_ABI || u32(header + 20u) != FX_ISA_AARCH64)
        return FX_CAPABILITY;
    if (!portable && memcmp(header + 24u, firmware, 32u) != 0) {
        if (foreign_out) *foreign_out = 1;
        return FX_CAPABILITY;
    }
    if (portable && entry_abi != FX_MODULE_ENTRY_SERVICES) return FX_CAPABILITY;
    uint64_t required = u64(header + 108u);
    if ((required & ~caps) != 0u) return FX_CAPABILITY;
    if (portable && (required & UINT64_C(0x80000)) != 0u) return FX_CAPABILITY;
    return FX_OK;
}

FxResult fx_module_preflight_metadata(const uint8_t *header, uint32_t header_avail, uint64_t package_size,
                                      const uint8_t firmware[32], uint64_t caps,
                                      FxModule *out, int *foreign_out) {
    if (foreign_out) *foreign_out = 0;
    if (!header || !firmware || !out) return FX_ARGUMENT;
    memset(out, 0, sizeof(*out));
    if (header_avail < FX_MODULE_HEADER) return FX_BOUNDS;
    uint32_t entry_abi = UINT32_MAX;
    FxResult r = fx_module_preflight_header(header, package_size, firmware, caps, &entry_abi, foreign_out);
    if (r != FX_OK) return r;
    uint32_t version = u32(header + 8u);
    uint32_t header_bytes = u32(header + 12u);
    if (header_avail < header_bytes) return FX_BOUNDS;
    FxModule candidate;
    memset(&candidate, 0, sizeof(candidate));
    candidate.header_bytes = header_bytes;
    candidate.period_ms = FX_MODULE_PERIOD_DEFAULT;
    candidate.budget_ms = FX_MODULE_BUDGET_DEFAULT;
    if (header_bytes > FX_MODULE_HEADER) {
        candidate.optional_capabilities = u64(header + 128u);
        candidate.header_flags = u32(header + 136u);
        if (!ext_flags_ok(header, header_bytes, candidate.header_flags)) return FX_BOUNDS;
        if ((candidate.header_flags & (FX_MODULE_HEADER_FLAG_MANDATORY_MASK & ~FX_MODULE_HEADER_FLAG_KNOWN_MANDATORY)) != 0u)
            return FX_CAPABILITY;
        if (candidate.header_flags & FX_MODULE_HEADER_FLAG_SCHEDULE) {
            if (header_bytes < FX_MODULE_HEADER_EXT_SCHED) return FX_BOUNDS;
            uint32_t pms = u32(header + 144u), bms = u32(header + 148u);
            if (pms) {
                if (pms < FX_MODULE_PERIOD_MIN || pms > FX_MODULE_PERIOD_MAX) return FX_BOUNDS;
                candidate.period_ms = pms;
            }
            if (bms) {
                if (bms < FX_MODULE_BUDGET_MIN || bms > FX_MODULE_BUDGET_MAX) return FX_BOUNDS;
                candidate.budget_ms = bms;
            }
        }
        if (candidate.header_flags & FX_MODULE_HEADER_FLAG_INIT_ARRAY) {
            if (entry_abi != FX_MODULE_ENTRY_NATIVE) return FX_CAPABILITY;
            if (header_bytes < FX_MODULE_HEADER_EXT_INIT) return FX_BOUNDS;
            candidate.init_array_offset = u32(header + 152u);
            candidate.init_array_count = u32(header + 156u);
            if (!candidate.init_array_count || candidate.init_array_count > FX_MODULE_INIT_ARRAY_MAX ||
                (candidate.init_array_offset & 7u) != 0u)
                return FX_BOUNDS;
        }
    }
    candidate.stacks = entry_abi == FX_MODULE_ENTRY_NATIVE
        ? (FxModuleStacks){0u, 0u}
        : (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    if (version == 3u) {
        candidate.stacks = (FxModuleStacks){u32(header + 120u), u32(header + 124u)};
        if (!fx_module_stacks_valid_v6(candidate.stacks)) return FX_BOUNDS;
    }
    candidate.abi = u32(header + 16u);
    candidate.entry_abi = entry_abi;
    candidate.isa = u32(header + 20u);
    candidate.bytes = u32(header + 92u);
    candidate.entry_offset = u32(header + 96u);
    candidate.segment_count = u32(header + 100u);
    candidate.relocation_count = u32(header + 104u);
    candidate.required_capabilities = u64(header + 108u);
    uint32_t image_limit = entry_abi == FX_MODULE_ENTRY_NATIVE ? FX_RESIDENT_IMAGE_LIMIT : FX_MODULE_MEMORY_LIMIT;
    if (candidate.bytes == 0u || candidate.bytes > image_limit ||
        candidate.segment_count == 0u || candidate.segment_count > FX_MODULE_SEGMENTS ||
        candidate.relocation_count > FX_MODULE_RELOCATIONS)
        return FX_BOUNDS;
    uint64_t tables_end = (uint64_t)header_bytes + (uint64_t)candidate.segment_count * 24u +
                          (uint64_t)candidate.relocation_count * 16u;
    if (tables_end > package_size) return FX_BOUNDS;
    *out = candidate;
    return FX_OK;
}

static FxResult inspect_core(const uint8_t *package, uint32_t size, const uint8_t firmware[32],
                             uint64_t caps, uint32_t capacity, const uint8_t *precomputed_body_sha,
                             uint8_t *whole_digest_out, FxModule *out) {
    if (!out) return FX_ARGUMENT;
    memset(out, 0, sizeof(*out));
    if (!package || !firmware || size < FX_MODULE_HEADER || size > FX_NATIVE_MODULE_PACKAGE_LIMIT) return FX_ARGUMENT;
    FxModule candidate; uint8_t hash[32]; uint32_t i, j, tables_end, relocations_start;
    uint32_t version = u32(package + 8u);
    uint32_t header_bytes = u32(package + 12u);
    uint32_t entry_abi = fx_module_header_entry(package, size);
    if (memcmp(package, "FENESTRA", 8u) != 0 || entry_abi == UINT32_MAX ||
        !header_bytes_valid(version, header_bytes, size) || u32(package + 88u) != size)
        return FX_BOUNDS;
    int portable = (memcmp(package + 24u, fx_module_portable_identity, 32u) == 0);
    if (u32(package + 16u) != FX_ABI || u32(package + 20u) != FX_ISA_AARCH64 ||
        (!portable && memcmp(package + 24u, firmware, 32u) != 0)) return FX_CAPABILITY;
    if (portable && entry_abi != FX_MODULE_ENTRY_SERVICES) return FX_CAPABILITY;
    if (precomputed_body_sha) {
        if (memcmp(precomputed_body_sha, package + 56u, 32u) != 0) return FX_INTEGRITY;
    } else if (whole_digest_out) {
        FxSha256 whole_ctx, body_ctx;
        fx_sha256_init(&whole_ctx);
        fx_sha256_init(&body_ctx);
        fx_sha256_update(&whole_ctx, package, FX_MODULE_HEADER);
        for (uint32_t off = FX_MODULE_HEADER; off < size;) {
            uint32_t step = size - off;
            if (step > 4096u) step = 4096u;
            fx_sha256_update(&whole_ctx, package + off, step);
            fx_sha256_update(&body_ctx, package + off, step);
            off += step;
        }
        fx_sha256_final(&body_ctx, hash);
        if (memcmp(hash, package + 56u, 32u) != 0) return FX_INTEGRITY;
        fx_sha256_final(&whole_ctx, whole_digest_out);
    } else {
        fx_sha256(package + FX_MODULE_HEADER, size - FX_MODULE_HEADER, hash);
        if (memcmp(hash, package + 56u, 32u) != 0) return FX_INTEGRITY;
    }
    memset(&candidate, 0, sizeof(candidate));
    candidate.header_bytes = header_bytes;
    candidate.period_ms = FX_MODULE_PERIOD_DEFAULT;
    candidate.budget_ms = FX_MODULE_BUDGET_DEFAULT;
    if (header_bytes > FX_MODULE_HEADER) {
        candidate.optional_capabilities = u64(package + 128u);
        candidate.header_flags = u32(package + 136u);
        if (!ext_flags_ok(package, header_bytes, candidate.header_flags)) return FX_BOUNDS;
        if ((candidate.header_flags & (FX_MODULE_HEADER_FLAG_MANDATORY_MASK & ~FX_MODULE_HEADER_FLAG_KNOWN_MANDATORY)) != 0u)
            return FX_CAPABILITY;
        if (candidate.header_flags & FX_MODULE_HEADER_FLAG_SCHEDULE) {
            if (header_bytes < FX_MODULE_HEADER_EXT_SCHED) return FX_BOUNDS;
            uint32_t pms = u32(package + 144u), bms = u32(package + 148u);
            if (pms) {
                if (pms < FX_MODULE_PERIOD_MIN || pms > FX_MODULE_PERIOD_MAX) return FX_BOUNDS;
                candidate.period_ms = pms;
            }
            if (bms) {
                if (bms < FX_MODULE_BUDGET_MIN || bms > FX_MODULE_BUDGET_MAX) return FX_BOUNDS;
                candidate.budget_ms = bms;
            }
        }
        if (candidate.header_flags & FX_MODULE_HEADER_FLAG_INIT_ARRAY) {
            if (entry_abi != FX_MODULE_ENTRY_NATIVE) return FX_CAPABILITY;
            if (header_bytes < FX_MODULE_HEADER_EXT_INIT) return FX_BOUNDS;
            candidate.init_array_offset = u32(package + 152u);
            candidate.init_array_count = u32(package + 156u);
            if (!candidate.init_array_count || candidate.init_array_count > FX_MODULE_INIT_ARRAY_MAX ||
                (candidate.init_array_offset & 7u) != 0u)
                return FX_BOUNDS;
        }
    }
    candidate.stacks = entry_abi == FX_MODULE_ENTRY_NATIVE
        ? (FxModuleStacks){0u, 0u}
        : (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    if (version == 3u) {
        candidate.stacks = (FxModuleStacks){u32(package + 120u), u32(package + 124u)};
        if (!fx_module_stacks_valid_v6(candidate.stacks)) return FX_BOUNDS;
    }
    candidate.abi = u32(package + 16u);
    candidate.entry_abi = entry_abi;
    candidate.isa = u32(package + 20u);
    candidate.bytes = u32(package + 92u);
    candidate.entry_offset = u32(package + 96u);
    candidate.segment_count = u32(package + 100u);
    candidate.relocation_count = u32(package + 104u);
    candidate.required_capabilities = u64(package + 108u);
    if ((candidate.required_capabilities & ~caps) != 0u) return FX_CAPABILITY;
    /* Portable SDK modules cannot claim raw firmware-address FX_SDK_NATIVE (1<<19). */
    if (portable && (candidate.required_capabilities & UINT64_C(0x80000)) != 0u) return FX_CAPABILITY;
    uint32_t image_limit = entry_abi == FX_MODULE_ENTRY_NATIVE ? FX_RESIDENT_IMAGE_LIMIT : FX_MODULE_MEMORY_LIMIT;
    if (candidate.bytes == 0u || candidate.bytes > capacity || candidate.bytes > image_limit ||
        candidate.segment_count == 0u || candidate.segment_count > FX_MODULE_SEGMENTS ||
        candidate.relocation_count > FX_MODULE_RELOCATIONS)
        return FX_BOUNDS;
    relocations_start = header_bytes + candidate.segment_count * 24u;
    tables_end = relocations_start + candidate.relocation_count * 16u;
    if (tables_end > size) return FX_BOUNDS;
    for (i = 0u; i < candidate.segment_count; ++i) {
        const uint8_t *p = package + header_bytes + i * 24u;
        FxSegment *s = &candidate.segments[i];
        s->image_offset = u32(p); s->file_offset = u32(p + 4u);
        s->file_bytes = u32(p + 8u); s->memory_bytes = u32(p + 12u);
        s->flags = u32(p + 16u); s->alignment = u32(p + 20u);
        if (s->memory_bytes == 0u || s->file_bytes > s->memory_bytes ||
            !span(s->image_offset, s->memory_bytes, candidate.bytes) ||
            s->file_offset < tables_end || !span(s->file_offset, s->file_bytes, size) ||
            (s->flags & ~FX_SEG_FLAG_MASK) != 0u || (s->flags & FX_READ) == 0u ||
            (s->flags & (FX_WRITE | FX_EXECUTE)) == (FX_WRITE | FX_EXECUTE) ||
            s->alignment == 0u || s->alignment > 4096u ||
            (s->alignment & (s->alignment - 1u)) != 0u ||
            (s->image_offset & (s->alignment - 1u)) != 0u)
            return FX_BOUNDS;
        /* Explicit FX_SEG_NOR_DECL replaces .rodata magic sniffing (P0-05).
         * Portable modules may declare multi-target FNOR v2 .nor files (SL-30);
         * runtime target_sha256 binding enforces exact firmware matching. */
        if (s->flags & FX_SEG_NOR_DECL) {
            if ((s->flags & FX_SEG_PERM_MASK) != FX_READ ||
                s->file_bytes != s->memory_bytes || s->memory_bytes < 16u)
                return FX_BOUNDS;
        }
        for (j = 0u; j < i; ++j) {
            const FxSegment *other = &candidate.segments[j];
            if (overlap(s->image_offset, s->memory_bytes, other->image_offset, other->memory_bytes) ||
                (s->file_bytes != 0u && other->file_bytes != 0u &&
                 overlap(s->file_offset, s->file_bytes, other->file_offset, other->file_bytes)))
                return FX_BOUNDS;
            if ((s->flags & FX_SEG_PERM_MASK) != (other->flags & FX_SEG_PERM_MASK) &&
                overlap(s->image_offset & ~4095u,
                        ((s->image_offset + s->memory_bytes + 4095u) & ~4095u) - (s->image_offset & ~4095u),
                        other->image_offset & ~4095u,
                        ((other->image_offset + other->memory_bytes + 4095u) & ~4095u) - (other->image_offset & ~4095u)))
                return FX_BOUNDS;
        }
    }
    if ((candidate.entry_offset & 3u) != 0u ||
        !in_segment(&candidate, candidate.entry_offset, 4u, FX_EXECUTE, 1)) return FX_BOUNDS;
    if (candidate.init_array_count) {
        uint64_t arr_bytes = (uint64_t)candidate.init_array_count * 8u;
        if (arr_bytes > UINT32_MAX ||
            !in_segment(&candidate, candidate.init_array_offset, (uint32_t)arr_bytes, FX_READ, 1))
            return FX_BOUNDS;
    }
    /* Strictly-ascending O(N) relocation validation for all .wlm packages.
     * Relocations are applied to private RAM before page sealing, so RELRO
     * (read-only non-executable) segments are supported alongside RW data (SL-15). */
    uint32_t prev_offset = 0u;
    for (i = 0u; i < candidate.relocation_count; ++i) {
        const uint8_t *p = package + relocations_start + i * 16u;
        uint32_t offset = u32(p), kind = u32(p + 4u);
        uint64_t value = u64(p + 8u);
        int target_ok = 0;
        for (j = 0u; j < candidate.segment_count; ++j) {
            const FxSegment *s = &candidate.segments[j];
            if (offset >= s->image_offset && span(offset - s->image_offset, 8u, s->memory_bytes) &&
                (s->flags & FX_READ) != 0u && (s->flags & FX_EXECUTE) == 0u) {
                target_ok = 1;
                break;
            }
        }
        if (kind != 1u || (offset & 7u) != 0u || !target_ok ||
            value > UINT32_MAX || !in_segment(&candidate, (uint32_t)value, 1u, FX_READ, 0))
            return FX_BOUNDS;
        if (i && offset <= prev_offset) return FX_BOUNDS;
        prev_offset = offset;
    }
    *out = candidate;
    return FX_OK;
}

FxResult fx_module_inspect(const uint8_t *package, uint32_t size, const uint8_t firmware[32],
                           uint64_t caps, uint32_t capacity, FxModule *out) {
    return inspect_core(package, size, firmware, caps, capacity, NULL, NULL, out);
}

FxResult fx_module_inspect_digest(const uint8_t *package, uint32_t size, const uint8_t firmware[32],
                                  uint64_t caps, uint32_t capacity, FxModule *out,
                                  uint8_t *whole_digest_out) {
    return inspect_core(package, size, firmware, caps, capacity, NULL, whole_digest_out, out);
}

static FxResult load_inspected_body(const uint8_t *package, uint32_t size,
                                    const FxModule *inspected, uint8_t *image,
                                    uint32_t capacity, FxModule *out) {
    if (!out) return FX_ARGUMENT;
    memset(out, 0, sizeof(*out));
    if (!package || !inspected || !image || !inspected->bytes || inspected->bytes > capacity ||
        inspected->header_bytes < FX_MODULE_HEADER || inspected->header_bytes > FX_MODULE_HEADER_MAX ||
        inspected->segment_count == 0u || inspected->segment_count > FX_MODULE_SEGMENTS ||
        inspected->relocation_count > FX_MODULE_RELOCATIONS)
        return FX_ARGUMENT;
    uintptr_t source_address = (uintptr_t)package;
    uintptr_t destination_address = (uintptr_t)image;
    if ((destination_address & 4095u) != 0u || size > UINTPTR_MAX - source_address ||
        capacity > UINTPTR_MAX - destination_address ||
        (source_address < destination_address + capacity && destination_address < source_address + size))
        return FX_ARGUMENT;
    uint32_t relocations_start = inspected->header_bytes + inspected->segment_count * 24u;
    uint32_t tables_end = relocations_start + inspected->relocation_count * 16u;
    if (tables_end > size) return FX_BOUNDS;
    FxModule candidate = *inspected;
    fx_ram_zero(image, candidate.bytes);
    for (uint32_t i = 0u; i < candidate.segment_count; ++i) {
        const FxSegment *s = &candidate.segments[i];
        fx_ram_copy(image + s->image_offset, package + s->file_offset, s->file_bytes);
    }
    for (uint32_t i = 0u; i < candidate.relocation_count; ++i) {
        const uint8_t *p = package + relocations_start + i * 16u;
        uint64_t value = (uint64_t)destination_address + u64(p + 8u);
        uint32_t offset = u32(p);
        for (uint32_t j = 0u; j < 8u; ++j) image[offset + j] = (uint8_t)(value >> (j * 8u));
    }
    candidate.prepared = 1u;
    *out = candidate;
    return FX_OK;
}

FxResult fx_module_load_inspected(const uint8_t *package, uint32_t size,
                                  const FxModule *inspected, uint8_t *image,
                                  uint32_t capacity, FxModule *out) {
    return load_inspected_body(package, size, inspected, image, capacity, out);
}

FxResult fx_module_prepare(const uint8_t *package, uint32_t size,
                           const uint8_t expected_digest[32], const uint8_t firmware[32],
                           uint64_t caps, uint8_t *image, uint32_t capacity, FxModule *out) {
    FxModule candidate;
    uint8_t whole_hash[32], body_hash[32];
    uintptr_t source_address, destination_address;
    if (out == NULL) return FX_ARGUMENT;
    memset(out, 0, sizeof(*out));
    if (package == NULL || image == NULL || expected_digest == NULL || firmware == NULL ||
        size < FX_MODULE_HEADER || size > FX_NATIVE_MODULE_PACKAGE_LIMIT) return FX_ARGUMENT;
    source_address = (uintptr_t)package;
    destination_address = (uintptr_t)image;
    if ((destination_address & 4095u) != 0u || size > UINTPTR_MAX - source_address ||
        capacity > UINTPTR_MAX - destination_address ||
        (source_address < destination_address + capacity && destination_address < source_address + size))
        return FX_ARGUMENT;
    /* Single cache-hot pass over [FX_MODULE_HEADER .. size) for both full-package
     * and body SHA-256 verification. */
    FxSha256 whole_ctx, body_ctx;
    fx_sha256_init(&whole_ctx);
    fx_sha256_init(&body_ctx);
    fx_sha256_update(&whole_ctx, package, FX_MODULE_HEADER);
    for (uint32_t off = FX_MODULE_HEADER; off < size;) {
        uint32_t step = size - off;
        if (step > 4096u) step = 4096u;
        fx_sha256_update(&whole_ctx, package + off, step);
        fx_sha256_update(&body_ctx, package + off, step);
        off += step;
    }
    fx_sha256_final(&whole_ctx, whole_hash);
    if (memcmp(whole_hash, expected_digest, 32u) != 0) return FX_INTEGRITY;
    fx_sha256_final(&body_ctx, body_hash);
    FxResult result = inspect_core(package, size, firmware, caps, capacity, body_hash, NULL, &candidate);
    if (result != FX_OK) return result;
    return load_inspected_body(package, size, &candidate, image, capacity, out);
}

FxResult fx_module_run_init_array(const FxModule *module, const uint8_t *image) {
    if (!module || !image) return FX_ARGUMENT;
    if (!module->init_array_count) return FX_OK;
    if (module->entry_abi != FX_MODULE_ENTRY_NATIVE) return FX_CAPABILITY;
    if (!module->prepared || module->init_array_count > FX_MODULE_INIT_ARRAY_MAX)
        return FX_STATE;
    uint64_t arr_bytes = (uint64_t)module->init_array_count * 8u;
    if (arr_bytes > UINT32_MAX ||
        !in_segment(module, module->init_array_offset, (uint32_t)arr_bytes, FX_READ, 1))
        return FX_BOUNDS;
    uintptr_t base = (uintptr_t)image;
    /* Validate every constructor address before calling any constructor. */
    for (uint32_t i = 0u; i < module->init_array_count; ++i) {
        uint64_t fn = u64(image + module->init_array_offset + i * 8u);
        if (!fn || fn == UINT64_MAX) continue;
        if (fn < (uint64_t)base) return FX_BOUNDS;
        uint64_t rel = fn - (uint64_t)base;
        if (rel > UINT32_MAX || (rel & 3u) != 0u ||
            !in_segment(module, (uint32_t)rel, 4u, FX_EXECUTE, 1))
            return FX_BOUNDS;
    }
    for (uint32_t i = 0u; i < module->init_array_count; ++i) {
        uint64_t fn = u64(image + module->init_array_offset + i * 8u);
        if (!fn || fn == UINT64_MAX) continue;
        ((void (*)(void))(uintptr_t)fn)();
    }
    return FX_OK;
}
