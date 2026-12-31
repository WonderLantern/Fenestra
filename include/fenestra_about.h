#ifndef FENESTRA_ABOUT_H
#define FENESTRA_ABOUT_H
#include "fenestra_native_menu.h"
#include "fenestra_native_namespace.h"
#include "fenestra_native_ui_reader.h"
#include "fenestra_native_display.h"
#include "fenestra_text_page.h"
#include "fenestra_memory.h"
#include <stdatomic.h>

#define FX_ABOUT_VERSION_STRING "1.0.0"
#define FX_ABOUT_FENESTRA_AUTHOR "R3tr0ooo"
#define FX_ABOUT_FENESTRA_CONTRIBUTORS FX_ABOUT_FENESTRA_AUTHOR
#define FX_ABOUT_FENESTRA_AUTHOR_FULL "R3tr0ooo & Fenestra Contributors"
#define FX_ABOUT_FENESTRA_COPYRIGHT "Copyright (c) 2026 R3tr0ooo and the Fenestra contributors"
#define FX_ABOUT_PORT_DEFAULT_COPYRIGHT "Copyright (c) 2026 " FX_ABOUT_FENESTRA_AUTHOR
#define FX_ABOUT_TEXT_COUNT 12u
#define FX_ABOUT_ROW_COUNT 7u
#define FX_ABOUT_HISTORY_MAX 16u
#define FX_ABOUT_DOC_BYTES 1792u
#define FX_ABOUT_LOGO_SIZE 16u
#define FX_ABOUT_LOGO_DATA_BYTES ((uint32_t)sizeof(FxSceneImage) + FX_ABOUT_LOGO_SIZE * FX_ABOUT_LOGO_SIZE * 4u)

/* Dedicated widget IDs clear of Fenestra (0x7ff0..0x7ffe), Wonder (0x7fc0..0x7fc3),
 * Apps (0x7b00..0x7b14), Manager (0x7d00..0x7d3f), and Module UI (0x8000..0xffff).
 * Logo display object 0x7fd0 avoids FxNativeDisplay's default 0x7fe0. */
enum {
    FX_ABOUT_ROW_FENESTRA = 0x7fe0u,
    FX_ABOUT_ROW_OVERVIEW = FX_ABOUT_ROW_FENESTRA,
    FX_ABOUT_ROW_FENESTRA_AUTHOR = 0x7fe1u,
    FX_ABOUT_ROW_FENESTRA_CONTRIBUTORS = FX_ABOUT_ROW_FENESTRA_AUTHOR,
    FX_ABOUT_ROW_PORT = 0x7fe2u,
    FX_ABOUT_ROW_VERSION = FX_ABOUT_ROW_PORT,
    FX_ABOUT_ROW_PORT_AUTHOR = 0x7fe3u,
    FX_ABOUT_ROW_PORT_CONTRIBUTORS = FX_ABOUT_ROW_PORT_AUTHOR,
    FX_ABOUT_ROW_LICENSE = 0x7fe4u,
    FX_ABOUT_ROW_CREDITS = 0x7fe5u,
    FX_ABOUT_ROW_BACK = 0x7fe6u,
    FX_ABOUT_READER_PREV = 0x7fe7u,
    FX_ABOUT_READER_NEXT = 0x7fe8u,
    FX_ABOUT_LOGO_OBJ = 0x7fd0u,
    FX_ABOUT_EGG_OBJ = 0x7fd1u
};

enum {
    FX_ABOUT_DOC_FENESTRA = 0u,
    FX_ABOUT_DOC_OVERVIEW = FX_ABOUT_DOC_FENESTRA,
    FX_ABOUT_DOC_PORT = 1u,
    FX_ABOUT_DOC_VERSION = FX_ABOUT_DOC_PORT,
    FX_ABOUT_DOC_LICENSE = 2u,
    FX_ABOUT_DOC_CREDITS = 3u,
    FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS = 4u,
    FX_ABOUT_DOC_PORT_CONTRIBUTORS = 5u,
    FX_ABOUT_DOC_EASTER_EGG = 6u,
    FX_ABOUT_DOC_MORE = FX_ABOUT_DOC_EASTER_EGG,
    FX_ABOUT_DOC_COUNT = 7u
};

/* Optional immutable easter-egg descriptor for Fenestra Core or a camera Port.
 * When NULL (or empty body + NULL on_open + NULL scene), entering the
 * Contributors row opens the Contributors list reader page instead. */
typedef struct FxAboutEasterEgg {
    const char *title;
    const char *body;
    uint32_t body_bytes;
    uint32_t reserved;
    void (*on_open)(void *ctx);
    void (*on_close)(void *ctx);
    void *ctx;
    const FxDemoScene *scene;
} FxAboutEasterEgg;

static inline int fx_about_easter_egg_active(const FxAboutEasterEgg *egg) {
    if (!egg) return 0;
    if (egg->body && (egg->body_bytes > 0u || egg->body[0] != '\0')) return 1;
    return egg->on_open != 0 || egg->scene != 0;
}

/* Immutable per-Port attribution & optional easter egg embedded in FxPortBoardProfile. */
typedef struct FxPortAboutInfo {
    const char *port_version;
    const char *port_author;
    const char *port_copyright;
    const char *port_tag;
    uint32_t route_count;
    uint32_t reserved;
    const FxAboutEasterEgg *easter_egg;
} FxPortAboutInfo;

typedef struct {
    FxSceneCommand commands[2];
    _Alignas(4) uint8_t data[FX_ABOUT_LOGO_DATA_BYTES];
    FxDemoScene scene;
} FxAboutLogo;

typedef struct FxAboutState {
    FxNativeMenu menu;
    FxNativeMenu reader;
    FxNativeDisplay display;
    FxNativeDisplay egg_display;
    FxAboutLogo logo;
    FxTextPage work;
    uint16_t display_text[FX_TEXT_PAGE_UNITS];
    uint16_t port_label_text[48];
    uint16_t port_author_text[48];
    char doc_buf[FX_ABOUT_DOC_BYTES];
    uint32_t doc_kind, doc_bytes;
    uint32_t offset, next, history_len;
    uint32_t history[FX_ABOUT_HISTORY_MAX];
    uint32_t pending, ready, measuring, retry;
    const FxAboutEasterEgg *fenestra_egg;
    const FxAboutEasterEgg *port_egg;
    const FxAboutEasterEgg *active_egg;
    uint32_t egg_scene_attached;
    uint16_t fenestra_author_text[48];
    _Atomic uint32_t initialized;
} FxAboutState;

static inline uint32_t fx_about_utf8_to_u16(uint16_t *dst, uint32_t cap,
                                            const char *src, uint32_t src_bytes) {
    if (!dst || !cap) return 0u;
    uint32_t out = 0u, i = 0u;
    while (src && i < src_bytes && src[i] != '\0' && out + 1u < cap) {
        uint32_t c = (uint8_t)src[i++];
        uint32_t cp = c;
        if (c >= 0x80u) {
            uint32_t extra = 0u, min_cp = 0u;
            if (c >= 0xc2u && c <= 0xdfu) { extra = 1u; min_cp = 0x80u; cp = c & 0x1fu; }
            else if (c >= 0xe0u && c <= 0xefu) { extra = 2u; min_cp = 0x800u; cp = c & 0x0fu; }
            else if (c >= 0xf0u && c <= 0xf4u) { extra = 3u; min_cp = 0x10000u; cp = c & 0x07u; }
            else { cp = (uint32_t)'?'; }
            if (extra > 0u) {
                if (extra > src_bytes - i) {
                    cp = (uint32_t)'?';
                } else {
                    uint32_t ok = 1u;
                    for (uint32_t k = 0u; k < extra; ++k) {
                        uint32_t b = (uint8_t)src[i + k];
                        if ((b & 0xc0u) != 0x80u) { ok = 0u; break; }
                        cp = (cp << 6u) | (b & 0x3fu);
                    }
                    if (ok && cp >= min_cp && cp <= 0x10ffffu &&
                        !(cp >= 0xd800u && cp <= 0xdfffu)) {
                        i += extra;
                    } else {
                        cp = (uint32_t)'?';
                    }
                }
            }
        }
        if (cp >= 0x10000u) {
            if (out + 2u >= cap) break;
            cp -= 0x10000u;
            dst[out++] = (uint16_t)(0xd800u + (cp >> 10u));
            dst[out++] = (uint16_t)(0xdc00u + (cp & 0x3ffu));
        } else {
            dst[out++] = (uint16_t)cp;
        }
    }
    dst[out] = 0u;
    return out;
}

static inline void fx_about_copy_ascii_u16(uint16_t *dst, uint32_t cap, const char *src) {
    (void)fx_about_utf8_to_u16(dst, cap, src, UINT32_MAX);
}

static inline int fx_about_is_contrib_sep(char ch) {
    return ch == ',' || ch == ';' || ch == '\n' || ch == '\r';
}

static inline int fx_about_is_space(char ch) {
    return ch == ' ' || ch == '\t';
}

static inline int fx_about_next_contributor(const char **cursor, const char **start, uint32_t *len) {
    if (!cursor || !*cursor || !start || !len) return 0;
    const char *p = *cursor;
    while (*p) {
        while (*p && (fx_about_is_contrib_sep(*p) || fx_about_is_space(*p))) ++p;
        if (!*p) break;
        const char *s = p;
        while (*p && !fx_about_is_contrib_sep(*p)) ++p;
        const char *e = p;
        while (e > s && fx_about_is_space(e[-1])) --e;
        if (e > s) {
            *start = s;
            *len = (uint32_t)(e - s);
            *cursor = p;
            return 1;
        }
    }
    *cursor = p;
    return 0;
}

static inline void fx_about_format_contributors_summary(uint16_t *dst, uint32_t cap,
                                                        const char *contributors) {
    if (!dst || !cap) return;
    const char *cur = contributors;
    const char *first = 0, *second = 0;
    uint32_t first_len = 0u, second_len = 0u;
    if (!fx_about_next_contributor(&cur, &first, &first_len)) {
        cur = FX_ABOUT_FENESTRA_AUTHOR;
        if (!fx_about_next_contributor(&cur, &first, &first_len)) {
            dst[0] = 0u;
            return;
        }
    }
    int has_more = fx_about_next_contributor(&cur, &second, &second_len);
    static const char suffix[] = " et al.";
    const uint32_t suffix_len = (uint32_t)(sizeof(suffix) - 1u);
    if (has_more && cap > suffix_len + 1u) {
        uint32_t n = fx_about_utf8_to_u16(dst, cap - suffix_len, first, first_len);
        for (uint32_t k = 0u; k < suffix_len && n + 1u < cap; ++k) {
            dst[n++] = (uint16_t)(uint8_t)suffix[k];
        }
        dst[n] = 0u;
    } else {
        (void)fx_about_utf8_to_u16(dst, cap, first, first_len);
    }
}

static inline void fx_about_render_logo_rgba8(uint32_t out[FX_ABOUT_LOGO_SIZE * FX_ABOUT_LOGO_SIZE]) {
    /* 16x16 luminous four-pane Fenestra window placeholder (32 B ROM). */
    static const uint16_t frame_mask[FX_ABOUT_LOGO_SIZE] = {
        0x0000u, 0x3ffcu, 0x7ffeu, 0x6186u,
        0x6186u, 0x6186u, 0x6186u, 0x7ffeu,
        0x7ffeu, 0x6186u, 0x6186u, 0x6186u,
        0x6186u, 0x7ffeu, 0x3ffcu, 0x0000u
    };
    for (uint32_t y = 0u; y < FX_ABOUT_LOGO_SIZE; ++y) {
        for (uint32_t x = 0u; x < FX_ABOUT_LOGO_SIZE; ++x) {
            uint32_t bit = (uint32_t)(frame_mask[y] >> (15u - x)) & 1u;
            if (bit) {
                out[y * FX_ABOUT_LOGO_SIZE + x] = UINT32_C(0xfff5e6d8);
            } else if (x >= 2u && x <= 13u && y >= 2u && y <= 13u) {
                out[y * FX_ABOUT_LOGO_SIZE + x] = UINT32_C(0xd0583b20);
            } else {
                out[y * FX_ABOUT_LOGO_SIZE + x] = UINT32_C(0x00000000);
            }
        }
    }
}

static inline void fx_about_build_logo_scene(FxAboutLogo *logo) {
    memset(logo, 0, sizeof(*logo));
    logo->commands[0] = (FxSceneCommand){FX_SCENE_CLEAR, 0u, 0u, 0u, FX_SCENE_CLEAR_TRANSPARENT, 0u};
    logo->commands[1] = (FxSceneCommand){FX_SCENE_IMAGE, 1136u, 48u, 96u, 96u, 0u};
    FxSceneImage img = {
        FX_ABOUT_LOGO_SIZE, FX_ABOUT_LOGO_SIZE, FX_ABOUT_LOGO_SIZE * 4u,
        FX_SCENE_RGBA8, (uint32_t)sizeof(FxSceneImage), 0u
    };
    memcpy(logo->data, &img, sizeof(img));
    uint32_t pixels[FX_ABOUT_LOGO_SIZE * FX_ABOUT_LOGO_SIZE];
    fx_about_render_logo_rgba8(pixels);
    memcpy(logo->data + sizeof(img), pixels, sizeof(pixels));
    logo->scene = (FxDemoScene){
        1280u, 800u, 2u, 2u, logo->commands,
        logo->data, FX_ABOUT_LOGO_DATA_BYTES, FX_ABOUT_LOGO_DATA_BYTES
    };
}

static inline void fx_about_append(char *dst, uint32_t cap, uint32_t *pos, const char *src) {
    if (!dst || !pos || !src || *pos + 1u >= cap) return;
    while (*src && *pos + 1u < cap) {
        dst[(*pos)++] = *src++;
    }
    dst[*pos] = 0;
}

static inline void fx_about_append_n(char *dst, uint32_t cap, uint32_t *pos, const char *src, uint32_t n) {
    if (!dst || !pos || !src || *pos + 1u >= cap) return;
    for (uint32_t i = 0u; i < n && src[i] && *pos + 1u < cap; ++i) {
        dst[(*pos)++] = src[i];
    }
    dst[*pos] = 0;
}

static inline void fx_about_append_hex32(char *dst, uint32_t cap, uint32_t *pos, uint32_t value) {
    static const char hex[] = "0123456789abcdef";
    char buf[9];
    for (uint32_t i = 0u; i < 8u; ++i) buf[i] = hex[(value >> (28u - i * 4u)) & 0xfu];
    buf[8] = 0;
    fx_about_append(dst, cap, pos, buf);
}

static inline void fx_about_append_u32(char *dst, uint32_t cap, uint32_t *pos, uint32_t value) {
    char tmp[12];
    uint32_t n = 0u;
    do { tmp[n++] = (char)('0' + (value % 10u)); value /= 10u; } while (value);
    while (n && *pos + 1u < cap) dst[(*pos)++] = tmp[--n];
    if (*pos < cap) dst[*pos] = 0;
}

static inline void fx_about_format_fenestra(const char *model, const char *version,
                                            char *out, uint32_t cap, uint32_t *pos) {
    fx_about_append(out, cap, pos,
        "Fenestra v" FX_ABOUT_VERSION_STRING "\n"
        "Core ABI: FxCorePort v4\n"
        "Contributors: " FX_ABOUT_FENESTRA_AUTHOR_FULL "\n"
        FX_ABOUT_FENESTRA_COPYRIGHT "\n"
        "License: PolyForm-Noncommercial-1.0.0 + EXCEPTIONS.md\n\n"
        "Modular camera extension platform running on ");
    fx_about_append(out, cap, pos, model ? model : "Unknown");
    fx_about_append(out, cap, pos, " ");
    fx_about_append(out, cap, pos, version ? version : "Unknown");
    fx_about_append(out, cap, pos, ".");
}

static inline void fx_about_format_port(const char *model, const char *version,
                                        uint32_t record_identity, const FxPortAboutInfo *pa,
                                        char *out, uint32_t cap, uint32_t *pos) {
    fx_about_append(out, cap, pos, "Port Information\nModel: ");
    fx_about_append(out, cap, pos, model ? model : "Unknown");
    fx_about_append(out, cap, pos, "\nFirmware: ");
    fx_about_append(out, cap, pos, version ? version : "Unknown");
    fx_about_append(out, cap, pos, "\nPort Version: ");
    fx_about_append(out, cap, pos, (pa && pa->port_version && pa->port_version[0]) ? pa->port_version : FX_ABOUT_VERSION_STRING);
    if (pa && pa->port_tag && pa->port_tag[0]) {
        fx_about_append(out, cap, pos, "\nPort Image: ");
        fx_about_append(out, cap, pos, pa->port_tag);
    }
    fx_about_append(out, cap, pos, "\nTarget Identity: 0x");
    fx_about_append_hex32(out, cap, pos, record_identity);
    if (pa && pa->route_count) {
        fx_about_append(out, cap, pos, "\nHook Routes: ");
        fx_about_append_u32(out, cap, pos, pa->route_count);
    }
    const char *pa_cur = pa ? pa->port_author : 0, *pa_item = 0; uint32_t pa_len = 0u;
    int has_pa = fx_about_next_contributor(&pa_cur, &pa_item, &pa_len);
    fx_about_append(out, cap, pos, "\nPort Contributors: ");
    fx_about_append(out, cap, pos, has_pa ? pa->port_author : FX_ABOUT_FENESTRA_AUTHOR);
    fx_about_append(out, cap, pos, "\nPort Copyright: ");
    fx_about_append(out, cap, pos, (pa && pa->port_copyright && pa->port_copyright[0]) ? pa->port_copyright : FX_ABOUT_PORT_DEFAULT_COPYRIGHT);
    fx_about_append(out, cap, pos, "\nCore ABI: FxCorePort v4 verified.");
}

static inline void fx_about_format_contributors_doc(const char *heading, const char *subtitle,
                                                    const char *contributors, const char *footer,
                                                    char *out, uint32_t cap, uint32_t *pos) {
    fx_about_append(out, cap, pos, heading ? heading : "Contributors");
    if (subtitle && subtitle[0]) {
        fx_about_append(out, cap, pos, "\n");
        fx_about_append(out, cap, pos, subtitle);
    }
    fx_about_append(out, cap, pos, "\n\n");
    const char *cur = contributors;
    const char *item = 0;
    uint32_t item_len = 0u, count = 0u;
    while (fx_about_next_contributor(&cur, &item, &item_len)) {
        fx_about_append(out, cap, pos, "- ");
        fx_about_append_n(out, cap, pos, item, item_len);
        fx_about_append(out, cap, pos, "\n");
        ++count;
    }
    if (!count) {
        fx_about_append(out, cap, pos, "- " FX_ABOUT_FENESTRA_AUTHOR "\n");
    }
    if (footer && footer[0]) {
        fx_about_append(out, cap, pos, "\n");
        fx_about_append(out, cap, pos, footer);
    }
}

static inline void fx_about_format_document_v4(uint32_t kind, const char *model, const char *version,
                                               uint32_t record_identity, const FxPortAboutInfo *port_about,
                                               char *out, uint32_t cap, uint32_t *out_bytes) {
    uint32_t pos = 0u;
    if (out && cap) out[0] = 0;
    if (kind == FX_ABOUT_DOC_FENESTRA) {
        fx_about_format_fenestra(model, version, out, cap, &pos);
    } else if (kind == FX_ABOUT_DOC_PORT) {
        fx_about_format_port(model, version, record_identity, port_about, out, cap, &pos);
    } else if (kind == FX_ABOUT_DOC_LICENSE) {
        fx_about_append(out, cap, &pos,
            "PolyForm Noncommercial License 1.0.0\n"
            "https://polyformproject.org/licenses/noncommercial/1.0.0\n"
            "with Commercial Photography Permission (EXCEPTIONS.md)\n\n"
            "Summary (full verbatim terms in LICENSE and EXCEPTIONS.md):\n"
            "- Noncommercial restriction is waived to install, run, internally reproduce, "
            "and modify Fenestra for operating cameras and producing photos, video, and audio, "
            "including paid assignments, commercial filmmaking, and internal business production.\n"
            "- Media outputs are not subject to the software license merely because Fenestra was used.\n"
            "- Selling, renting, charging for access, commercial distribution, and paid installation, "
            "flashing, activation, or update services are NOT authorized.\n"
            "- Independent .wlm modules without Fenestra code stay under their authors' terms. "
            "Derivative .wlm modules incorporating Fenestra code remain under PolyForm Noncommercial "
            "1.0.0 and EXCEPTIONS.md for that code.\n"
            "- Required notices, patent license/defense, cure terms, and warranty disclaimers remain in effect.");
    } else if (kind == FX_ABOUT_DOC_CREDITS) {
        fx_about_append(out, cap, &pos,
            "Required Notice: Fenestra (" FX_ABOUT_FENESTRA_COPYRIGHT "). "
            "Not affiliated with or endorsed by Nikon or RED.\n\n"
            "Contributors: " FX_ABOUT_FENESTRA_AUTHOR_FULL "\n"
            "No rights to Nikon or RED firmware, trademarks, or third-party materials are granted.\n\n"
            "PolyForm Noncommercial License 1.0.0 text is published by the PolyForm Project. "
            "The commercial photography permission is a separate grant in EXCEPTIONS.md.");
    } else if (kind == FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS) {
        fx_about_format_contributors_doc(
            "Fenestra Contributors",
            "Fenestra v" FX_ABOUT_VERSION_STRING,
            FX_ABOUT_FENESTRA_CONTRIBUTORS,
            FX_ABOUT_FENESTRA_COPYRIGHT,
            out, cap, &pos);
    } else if (kind == FX_ABOUT_DOC_PORT_CONTRIBUTORS) {
        char sub[96];
        uint32_t spos = 0u;
        sub[0] = 0;
        fx_about_append(sub, sizeof(sub), &spos, model ? model : "Unknown");
        fx_about_append(sub, sizeof(sub), &spos, " ");
        fx_about_append(sub, sizeof(sub), &spos, version ? version : "Unknown");
        fx_about_append(sub, sizeof(sub), &spos, " (Port v");
        fx_about_append(sub, sizeof(sub), &spos, (port_about && port_about->port_version && port_about->port_version[0]) ? port_about->port_version : FX_ABOUT_VERSION_STRING);
        fx_about_append(sub, sizeof(sub), &spos, ")");
        fx_about_format_contributors_doc(
            "Port Contributors",
            sub,
            (port_about && port_about->port_author) ? port_about->port_author : FX_ABOUT_FENESTRA_AUTHOR,
            (port_about && port_about->port_copyright && port_about->port_copyright[0]) ? port_about->port_copyright : FX_ABOUT_PORT_DEFAULT_COPYRIGHT,
            out, cap, &pos);
    }
    if (out_bytes) *out_bytes = pos;
}

static inline void fx_about_format_document(uint32_t kind, const char *model, const char *version,
                                            uint32_t record_identity, char *out, uint32_t cap, uint32_t *out_bytes) {
    fx_about_format_document_v4(kind, model, version, record_identity, 0, out, cap, out_bytes);
}

static inline void fx_about_sync_display_preview(FxAboutState *ab) {
    (void)fx_about_utf8_to_u16(ab->display_text, FX_TEXT_PAGE_UNITS, ab->doc_buf, ab->doc_bytes);
}

static inline void fx_about_select_doc_v4(FxAboutState *ab, uint32_t kind, const char *model,
                                          const char *version, uint32_t record_identity,
                                          const FxPortAboutInfo *port_about) {
    if (!ab) return;
    if (kind >= FX_ABOUT_DOC_EASTER_EGG) kind = FX_ABOUT_DOC_FENESTRA;
    ab->doc_kind = kind;
    ab->active_egg = 0;
    ab->offset = 0u;
    ab->next = 0u;
    ab->history_len = 0u;
    ab->pending = 1u;
    ab->ready = 0u;
    ab->retry = 0u;
    fx_about_format_document_v4(kind, model, version, record_identity, port_about,
                                ab->doc_buf, sizeof(ab->doc_buf), &ab->doc_bytes);
    fx_about_sync_display_preview(ab);
}

static inline void fx_about_select_doc(FxAboutState *ab, uint32_t kind, const char *model,
                                       const char *version, uint32_t record_identity) {
    fx_about_select_doc_v4(ab, kind, model, version, record_identity, 0);
}

static inline int fx_about_select_easter_egg(FxAboutState *ab, const FxAboutEasterEgg *egg) {
    if (!ab || !fx_about_easter_egg_active(egg)) return 0;
    ab->doc_kind = FX_ABOUT_DOC_EASTER_EGG;
    ab->active_egg = egg;
    ab->offset = 0u;
    ab->next = 0u;
    ab->history_len = 0u;
    ab->pending = 1u;
    ab->ready = 0u;
    ab->retry = 0u;
    uint32_t pos = 0u;
    ab->doc_buf[0] = 0;
    if (egg->title && egg->title[0]) {
        fx_about_append(ab->doc_buf, sizeof(ab->doc_buf), &pos, egg->title);
        if (egg->body && (egg->body_bytes > 0u || egg->body[0] != '\0'))
            fx_about_append(ab->doc_buf, sizeof(ab->doc_buf), &pos, "\n\n");
    }
    if (egg->body) {
        if (egg->body_bytes > 0u)
            fx_about_append_n(ab->doc_buf, sizeof(ab->doc_buf), &pos, egg->body, egg->body_bytes);
        else
            fx_about_append(ab->doc_buf, sizeof(ab->doc_buf), &pos, egg->body);
    }
    if (!pos) fx_about_append(ab->doc_buf, sizeof(ab->doc_buf), &pos, " ");
    ab->doc_bytes = pos;
    fx_about_sync_display_preview(ab);
    return 1;
}

static inline int fx_about_reader_enabled(const FxAboutState *ab, uint32_t option) {
    if (!ab || option > 1u) return 0;
    if (!ab->ready) return ab->retry && ab->pending == 1u && option == 1u;
    if (ab->pending) return 0;
    if (option == 0u) return ab->history_len > 0u;
    return ab->next < ab->doc_bytes;
}

static inline int fx_about_reader_step(FxAboutState *ab, uint32_t option) {
    if (!fx_about_reader_enabled(ab, option)) return 0;
    if (!ab->ready) {
        ab->pending = 1u;
        return 1;
    }
    ab->pending = option ? 2u : 3u;
    return 1;
}

typedef struct {
    FxAboutState *ab;
    const FxNativeUiReaderProfile *profile;
    void *object;
} FxAboutMeasureCtx;

static inline FxResult fx_about_measure_cb(void *context, const uint16_t *text, uint32_t units, int32_t dimensions[2]) {
    FxAboutMeasureCtx *m = (FxAboutMeasureCtx *)context;
    (void)text;
    (void)units;
    (void)((uint32_t (*)(void *))(uintptr_t)m->profile->title.release_text)(m->object);
    int16_t size[2] = {0, 0};
    if (!((uint32_t (*)(void *, int16_t *))(uintptr_t)m->profile->measure)(m->object, size)) return FX_BUSY;
    dimensions[0] = size[0];
    dimensions[1] = size[1];
    return FX_OK;
}

static inline void fx_about_finish_refresh_error(FxAboutState *ab, FxResult r) {
    if (ab->ready) {
        ab->pending = 0u;
        ab->retry = 0u;
    } else if (r == FX_BUSY || r == FX_STATE) {
        ab->pending = 1u;
        ab->retry = 1u;
    } else {
        ab->pending = 0u;
        ab->retry = 0u;
    }
}

static inline FxResult fx_about_reader_refresh(FxAboutState *ab, const FxNativeUiReaderProfile *profile) {
    if (!ab || !profile || !profile->measure || !profile->bounds) return FX_ARGUMENT;
    if (!ab->pending) return FX_EMPTY;
    FxNativePage *page = &ab->reader.page;
    void *object = 0;
    FxResult r = fx_native_title_object(&profile->title, page, &object);
    if (r != FX_OK) {
        fx_about_finish_refresh_error(ab, r);
        return r;
    }
    int16_t bounds[4] = {0, 0, 0, 0};
    if (fx_native_page_modal(page)) {
        memcpy(bounds, (const uint8_t *)object + 0xd0u, sizeof(bounds));
    } else {
        ((void (*)(void *, int16_t *))(uintptr_t)profile->bounds)(object, bounds);
    }
    int32_t width = (int32_t)bounds[2] - bounds[0];
    int32_t height = (int32_t)bounds[3] - bounds[1];
    if (width <= 0 || height <= 0) {
        (void)((uint32_t (*)(void *))(uintptr_t)profile->title.release_text)(object);
        fx_about_finish_refresh_error(ab, FX_STATE);
        return FX_STATE;
    }
    uint32_t offset = ab->offset;
    if (ab->pending == 2u) offset = ab->next;
    else if (ab->pending == 3u && ab->history_len > 0u) offset = ab->history[ab->history_len - 1u];
    FxAboutMeasureCtx m = {ab, profile, object};
    ab->measuring = 1u;
    r = fx_text_page(&ab->work, ab->doc_buf, ab->doc_bytes, offset, width, height,
                     fx_about_measure_cb, &m);
    ab->measuring = 0u;
    (void)((uint32_t (*)(void *))(uintptr_t)profile->title.release_text)(object);
    if (r == FX_OK) {
        if (ab->pending == 2u) {
            if (ab->history_len < FX_ABOUT_HISTORY_MAX) {
                ab->history[ab->history_len++] = ab->offset;
            } else {
                memmove(ab->history, ab->history + 1u,
                        (FX_ABOUT_HISTORY_MAX - 1u) * sizeof(ab->history[0]));
                ab->history[FX_ABOUT_HISTORY_MAX - 1u] = ab->offset;
            }
        } else if (ab->pending == 3u && ab->history_len > 0u) {
            --ab->history_len;
        }
        memcpy(ab->display_text, ab->work.text, (ab->work.units + 1u) * sizeof(uint16_t));
        ab->offset = offset;
        ab->next = ab->work.next;
        ab->pending = 0u;
        ab->ready = 1u;
        ab->retry = 0u;
    } else {
        fx_about_finish_refresh_error(ab, r);
    }
    return r;
}

static inline int fx_about_u16_result(const uint16_t *src, uint32_t max_units,
                                      const uint16_t **text, uint32_t *bytes) {
    static const uint16_t blank[] = u" ";
    if (!src || !src[0]) src = blank;
    uint32_t units = 0u;
    while (units + 1u < max_units && src[units]) ++units;
    *text = src;
    *bytes = units * 2u;
    return 1;
}

static inline int fx_about_menu_text(const FxAboutState *ab, uint32_t offset, const uint16_t **text, uint32_t *bytes) {
    const uint16_t *v = u"";
    uint32_t n = 0u;
#define FX_AB_TXT(t) do { static const uint16_t x[] = u"" t; v = x; n = (uint32_t)sizeof(x) - 2u; } while (0)
    switch (offset) {
    case 0u: FX_AB_TXT("About"); break;
    case 1u: FX_AB_TXT("Fenestra"); break;
    case 2u: FX_AB_TXT("Fenestra Contributors"); break;
    case 3u: FX_AB_TXT("Port"); break;
    case 4u: FX_AB_TXT("Port Contributors"); break;
    case 5u: FX_AB_TXT("License"); break;
    case 6u: FX_AB_TXT("Credits & Notice"); break;
    case 7u:
        if (ab) return fx_about_u16_result(ab->measuring ? ab->work.text : ab->display_text, FX_TEXT_PAGE_UNITS, text, bytes);
        FX_AB_TXT(" ");
        break;
    case 8u: FX_AB_TXT("v" FX_ABOUT_VERSION_STRING); break;
    case 9u:
        if (ab && ab->fenestra_author_text[0]) return fx_about_u16_result(ab->fenestra_author_text, 48u, text, bytes);
        FX_AB_TXT(FX_ABOUT_FENESTRA_AUTHOR);
        break;
    case 10u:
        if (ab && ab->port_label_text[0]) return fx_about_u16_result(ab->port_label_text, 48u, text, bytes);
        FX_AB_TXT("v" FX_ABOUT_VERSION_STRING);
        break;
    case 11u:
        if (ab && ab->port_author_text[0]) return fx_about_u16_result(ab->port_author_text, 48u, text, bytes);
        FX_AB_TXT(FX_ABOUT_FENESTRA_AUTHOR);
        break;
    default:
        return 0;
    }
#undef FX_AB_TXT
    *text = v;
    *bytes = n;
    return 1;
}

static inline FxResult fx_about_build_pages_v4(FxAboutState *ab, const FxNativeMenuProfile *list_profile,
                                               const FxNativeDialogStyle *dialog, const FxNativeUiReaderProfile *reader_profile,
                                               uint32_t about_text_base, uint32_t prev_text_id, uint32_t next_text_id, uint32_t back_text_id,
                                               const uintptr_t row_actions[FX_ABOUT_ROW_COUNT], uintptr_t prev_action, uintptr_t next_action,
                                               const uintptr_t list_callbacks[5], const uintptr_t reader_callbacks[5],
                                               const FxAboutEasterEgg *fenestra_egg, const FxAboutEasterEgg *port_egg,
                                               const char *model, const FxPortAboutInfo *port_about) {
    if (!ab || !list_profile || !dialog || !reader_profile || !row_actions || !list_callbacks || !reader_callbacks)
        return FX_ARGUMENT;
    if (atomic_load_explicit(&ab->initialized, memory_order_acquire)) return FX_OK;
    ab->fenestra_egg = fenestra_egg;
    ab->port_egg = port_egg;
    ab->active_egg = 0;
    ab->egg_scene_attached = 0u;
    fx_about_copy_ascii_u16(ab->port_label_text, 48u, model ? model : "Port");
    fx_about_format_contributors_summary(ab->fenestra_author_text, 48u, FX_ABOUT_FENESTRA_CONTRIBUTORS);
    fx_about_format_contributors_summary(ab->port_author_text, 48u,
        (port_about && port_about->port_author) ? port_about->port_author : FX_ABOUT_FENESTRA_AUTHOR);
    FxNativeMenuProfile about_prof = *list_profile;
    about_prof.back = FX_NATIVE_FENESTRA_PAGE;
    FxNativeEntry rows[FX_ABOUT_ROW_COUNT] = {
        {about_text_base + 1u, FX_ABOUT_ROW_FENESTRA,        1u, 1u, row_actions[0], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 2u, FX_ABOUT_ROW_FENESTRA_AUTHOR, 1u, 1u, row_actions[1], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 3u, FX_ABOUT_ROW_PORT,            1u, 1u, row_actions[2], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 4u, FX_ABOUT_ROW_PORT_AUTHOR,     1u, 1u, row_actions[3], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 5u, FX_ABOUT_ROW_LICENSE,         1u, 0u, row_actions[4], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 6u, FX_ABOUT_ROW_CREDITS,         1u, 0u, row_actions[5], FX_NATIVE_ABOUT_READER_PAGE},
        {back_text_id,         FX_ABOUT_ROW_BACK,            0u, 0u, row_actions[6], FX_NATIVE_FENESTRA_PAGE}
    };
    FxResult r = fx_native_menu_build(&ab->menu, &about_prof, FX_NATIVE_ABOUT_PAGE, about_text_base, rows, FX_ABOUT_ROW_COUNT, list_callbacks);
    if (r != FX_OK) return r;
    FxNativeMenuProfile rprof = *list_profile;
    rprof.page = &ab->menu.page;
    rprof.back = FX_NATIVE_ABOUT_PAGE;
    FxNativeEntry buttons[2] = {
        {prev_text_id, FX_ABOUT_READER_PREV, 0u, 0u, prev_action, list_profile->stay},
        {next_text_id, FX_ABOUT_READER_NEXT, 0u, 0u, next_action, list_profile->stay}
    };
    r = fx_native_menu_build_style(&ab->reader, &rprof, FX_NATIVE_ABOUT_READER_PAGE, about_text_base + 7u,
                                   buttons, 2u, reader_callbacks, dialog);
    if (r != FX_OK) return r;
    r = fx_native_menu_reader_layout(&ab->reader, reader_profile->width, reader_profile->height);
    if (r != FX_OK) return r;
    fx_about_build_logo_scene(&ab->logo);
    memset(&ab->display, 0, sizeof(ab->display));
    ab->display.object_id = FX_ABOUT_LOGO_OBJ;
    ab->display.exact_colors = 1u;
    atomic_store_explicit(&ab->display.preserve_backdrop, 1u, memory_order_release);
    memset(&ab->egg_display, 0, sizeof(ab->egg_display));
    ab->egg_display.object_id = FX_ABOUT_EGG_OBJ;
    ab->egg_display.exact_colors = 1u;
    atomic_store_explicit(&ab->egg_display.preserve_backdrop, 1u, memory_order_release);
    atomic_store_explicit(&ab->initialized, 1u, memory_order_release);
    return FX_OK;
}

static inline FxResult fx_about_build_pages(FxAboutState *ab, const FxNativeMenuProfile *list_profile,
                                            const FxNativeDialogStyle *dialog, const FxNativeUiReaderProfile *reader_profile,
                                            uint32_t about_text_base, uint32_t prev_text_id, uint32_t next_text_id, uint32_t back_text_id,
                                            const uintptr_t row_actions[6], uintptr_t prev_action, uintptr_t next_action,
                                            const uintptr_t list_callbacks[5], const uintptr_t reader_callbacks[5]) {
    if (!row_actions) return FX_ARGUMENT;
    uintptr_t actions7[FX_ABOUT_ROW_COUNT] = {
        row_actions[0], row_actions[5], row_actions[1], row_actions[5],
        row_actions[2], row_actions[3], row_actions[5]
    };
    return fx_about_build_pages_v4(ab, list_profile, dialog, reader_profile, about_text_base,
                                   prev_text_id, next_text_id, back_text_id, actions7,
                                   prev_action, next_action, list_callbacks, reader_callbacks,
                                   0, 0, 0, 0);
}

#endif
