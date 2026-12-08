#include <stddef.h>
#include <stdint.h>

/* The supported GNU/Clang native toolchains provide a byte-alias-safe word
 * type. Never cast an unaligned pointer, overread a tail, or access beyond the
 * supplied object. Strictly honors -mstrict-align on AArch64. */
#if defined(__GNUC__) || defined(__clang__)
typedef uint64_t FxRamWord __attribute__((__may_alias__));
#define FX_RAM_WORDS 1
#endif

void *fx_memset(void *destination, int value, size_t bytes) {
    uint8_t *p = destination;
    uint8_t byte = (uint8_t)value;
#ifdef FX_RAM_WORDS
    if (bytes >= 16u) {
        while (((uintptr_t)p & 7u) != 0u) { *p++ = byte; --bytes; }
        uint64_t word = (uint64_t)byte * UINT64_C(0x0101010101010101);
        FxRamWord *d = (FxRamWord *)p;
        while (bytes >= 32u) { d[0] = word; d[1] = word; d[2] = word; d[3] = word; d += 4; bytes -= 32u; }
        while (bytes >= 8u) { *d++ = word; bytes -= 8u; }
        p = (uint8_t *)d;
    }
#endif
    while (bytes != 0u) { *p++ = byte; --bytes; }
    return destination;
}

void *fx_memcpy(void *destination, const void *source, size_t bytes) {
    uint8_t *p = destination;
    const uint8_t *q = source;
#ifdef FX_RAM_WORDS
    if (bytes >= 16u && (((uintptr_t)p ^ (uintptr_t)q) & 7u) == 0u) {
        while (((uintptr_t)p & 7u) != 0u) { *p++ = *q++; --bytes; }
        FxRamWord *d = (FxRamWord *)p;
        const FxRamWord *s = (const FxRamWord *)q;
        while (bytes >= 32u) { d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = s[3]; d += 4; s += 4; bytes -= 32u; }
        while (bytes >= 8u) { *d++ = *s++; bytes -= 8u; }
        p = (uint8_t *)d;
        q = (const uint8_t *)s;
    }
#endif
    while (bytes != 0u) { *p++ = *q++; --bytes; }
    return destination;
}

void *fx_memmove(void *destination, const void *source, size_t bytes) {
    uint8_t *p = destination;
    const uint8_t *q = source;
    if (p == q || !bytes) return destination;
    if ((uintptr_t)p > (uintptr_t)q && (uintptr_t)p - (uintptr_t)q < bytes) {
        p += bytes;
        q += bytes;
#ifdef FX_RAM_WORDS
        if (bytes >= 16u && (((uintptr_t)p ^ (uintptr_t)q) & 7u) == 0u) {
            while (((uintptr_t)p & 7u) != 0u) { *--p = *--q; --bytes; }
            FxRamWord *d = (FxRamWord *)p;
            const FxRamWord *s = (const FxRamWord *)q;
            while (bytes >= 32u) { d -= 4; s -= 4; d[3] = s[3]; d[2] = s[2]; d[1] = s[1]; d[0] = s[0]; bytes -= 32u; }
            while (bytes >= 8u) { *--d = *--s; bytes -= 8u; }
            p = (uint8_t *)d;
            q = (const uint8_t *)s;
        }
#endif
        while (bytes) { *--p = *--q; --bytes; }
    } else {
        return fx_memcpy(destination, source, bytes);
    }
    return destination;
}

int fx_memcmp(const void *left, const void *right, size_t bytes) {
    const uint8_t *p = left, *q = right;
#ifdef FX_RAM_WORDS
    if (bytes >= 16u && (((uintptr_t)p ^ (uintptr_t)q) & 7u) == 0u) {
        while (((uintptr_t)p & 7u) != 0u) {
            if (*p != *q) return (int)*p - (int)*q;
            ++p; ++q; --bytes;
        }
        const FxRamWord *a = (const FxRamWord *)p, *b = (const FxRamWord *)q;
        while (bytes >= 8u) {
            if (*a != *b) {
                p = (const uint8_t *)a;
                q = (const uint8_t *)b;
                for (unsigned k = 0u; k < 8u; ++k)
                    if (p[k] != q[k]) return (int)p[k] - (int)q[k];
            }
            ++a; ++b; bytes -= 8u;
        }
        p = (const uint8_t *)a;
        q = (const uint8_t *)b;
    }
#endif
    while (bytes != 0u) {
        if (*p != *q) return (int)*p - (int)*q;
        ++p; ++q; --bytes;
    }
    return 0;
}

void *fx_ram_copy(void *destination, const void *source, size_t bytes) {
    return fx_memcpy(destination, source, bytes);
}
void fx_ram_zero(void *destination, size_t bytes) {
    (void)fx_memset(destination, 0, bytes);
}
int fx_ram_equal(const void *left, const void *right, size_t bytes) {
    return fx_memcmp(left, right, bytes) == 0;
}

#ifdef FX_FREESTANDING
/* Compilers may emit ABI memory calls for struct assignments even with
 * -ffreestanding. These symbols resolve to our implementation, not libc. */
void *memcpy(void *destination, const void *source, size_t bytes) {
    return fx_memcpy(destination, source, bytes);
}
void *memset(void *destination, int value, size_t bytes) {
    return fx_memset(destination, value, bytes);
}
void *memmove(void *destination, const void *source, size_t bytes) {
    return fx_memmove(destination, source, bytes);
}
int memcmp(const void *left, const void *right, size_t bytes) {
    return fx_memcmp(left, right, bytes);
}
#endif
