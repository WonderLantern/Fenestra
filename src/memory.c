#include <stddef.h>
#include <stdint.h>

/* The supported GNU/Clang native toolchains provide a byte-alias-safe word
 * type. Never cast an unaligned pointer, overread a tail, or access beyond the
 * supplied object. Strictly honors -mstrict-align on AArch64. */
#if defined(__GNUC__) || defined(__clang__)
typedef uint64_t FxRamWord __attribute__((__may_alias__));
typedef uint32_t FxRamWord32 __attribute__((__may_alias__));
#if !defined(FX_RAM_TINY)
#define FX_RAM_WORDS 1
#endif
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
    while (bytes--) *p++ = byte;
    return destination;
}

void *fx_memcpy(void *destination, const void *source, size_t bytes) {
    uint8_t *p = destination;
    const uint8_t *q = source;
#ifdef FX_RAM_WORDS
    if (bytes >= 16u) {
        uintptr_t diff = ((uintptr_t)p ^ (uintptr_t)q);
        if ((diff & 7u) == 0u) {
            while (((uintptr_t)p & 7u) != 0u) { *p++ = *q++; --bytes; }
            FxRamWord *d = (FxRamWord *)p;
            const FxRamWord *s = (const FxRamWord *)q;
            while (bytes >= 32u) { d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = s[3]; d += 4; s += 4; bytes -= 32u; }
            while (bytes >= 8u) { *d++ = *s++; bytes -= 8u; }
            p = (uint8_t *)d;
            q = (const uint8_t *)s;
        } else if ((diff & 3u) == 0u) {
            while (((uintptr_t)p & 3u) != 0u) { *p++ = *q++; --bytes; }
            FxRamWord32 *d = (FxRamWord32 *)p;
            const FxRamWord32 *s = (const FxRamWord32 *)q;
            while (bytes >= 16u) { d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = s[3]; d += 4; s += 4; bytes -= 16u; }
            while (bytes >= 4u) { *d++ = *s++; bytes -= 4u; }
            p = (uint8_t *)d;
            q = (const uint8_t *)s;
        }
#if defined(__BYTE_ORDER__) && (__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__)
        else if (bytes >= 32u) {
            /* Strict-align-safe unaligned 64-bit shifting copy: assemble the
             * leading partial source word strictly from [source, source+bytes)
             * so every byte read and every aligned 64-bit load stays strictly
             * within [source, source + bytes) with zero under-read or over-read. */
            while (((uintptr_t)p & 7u) != 0u) { *p++ = *q++; --bytes; }
            unsigned skew = (unsigned)((uintptr_t)q & 7u);
            unsigned rshift = skew * 8u;
            unsigned lshift = 64u - rshift;
            unsigned lead = 8u - skew;
            uint64_t prev = 0u;
            for (unsigned i = skew; i < 8u; ++i)
                prev |= ((uint64_t)(*q++)) << (i * 8u);
            /* q is now 8-byte aligned and strictly inside [source, source + bytes). */
            const FxRamWord *s = (const FxRamWord *)q;
            FxRamWord *d = (FxRamWord *)p;
            size_t tail_safe = bytes - lead;
            while (tail_safe >= 8u) {
                uint64_t next = *s++;
                *d++ = (prev >> rshift) | (next << lshift);
                prev = next;
                bytes -= 8u;
                tail_safe -= 8u;
            }
            p = (uint8_t *)d;
            q = ((const uint8_t *)s) - lead;
        }
#endif
    }
#endif
    while (bytes--) *p++ = *q++;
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
    if (bytes >= 16u) {
        uintptr_t diff = ((uintptr_t)p ^ (uintptr_t)q);
        if ((diff & 7u) == 0u) {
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
        } else if ((diff & 3u) == 0u) {
            while (((uintptr_t)p & 3u) != 0u) {
                if (*p != *q) return (int)*p - (int)*q;
                ++p; ++q; --bytes;
            }
            const FxRamWord32 *a = (const FxRamWord32 *)p, *b = (const FxRamWord32 *)q;
            while (bytes >= 4u) {
                if (*a != *b) {
                    p = (const uint8_t *)a;
                    q = (const uint8_t *)b;
                    for (unsigned k = 0u; k < 4u; ++k)
                        if (p[k] != q[k]) return (int)p[k] - (int)q[k];
                }
                ++a; ++b; bytes -= 4u;
            }
            p = (const uint8_t *)a;
            q = (const uint8_t *)b;
        }
    }
#endif
    int diff = 0;
    while (bytes-- && !(diff = (int)*p++ - (int)*q++)) {}
    return diff;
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
#if defined(FX_RAM_TINY) && (defined(__GNUC__) || defined(__clang__))
void *memcpy(void *, const void *, size_t) __attribute__((alias("fx_memcpy")));
void *memset(void *, int, size_t) __attribute__((alias("fx_memset")));
void *memmove(void *, const void *, size_t) __attribute__((alias("fx_memmove")));
int memcmp(const void *, const void *, size_t) __attribute__((alias("fx_memcmp")));
#else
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
#endif
