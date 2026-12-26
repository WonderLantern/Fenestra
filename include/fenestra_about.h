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
#define FX_ABOUT_TEXT_COUNT 8u
#define FX_ABOUT_ROW_COUNT 6u
#define FX_ABOUT_HISTORY_MAX 16u
#define FX_ABOUT_DOC_BYTES 1792u
#define FX_ABOUT_LOGO_SIZE 16u
#define FX_ABOUT_LOGO_DATA_BYTES ((uint32_t)sizeof(FxSceneImage) + FX_ABOUT_LOGO_SIZE * FX_ABOUT_LOGO_SIZE * 4u)

/* Dedicated widget IDs clear of Fenestra (0x7ff0..0x7ffe), Wonder (0x7fc0..0x7fc3),
 * Apps (0x7b00..0x7b14), Manager (0x7d00..0x7d3f), and Module UI (0x8000..0xffff).
 * Logo display object 0x7fd0 avoids FxNativeDisplay's default 0x7fe0. */
enum {
    FX_ABOUT_ROW_OVERVIEW = 0x7fe0u,
    FX_ABOUT_ROW_VERSION = 0x7fe1u,
    FX_ABOUT_ROW_LICENSE = 0x7fe2u,
    FX_ABOUT_ROW_CREDITS = 0x7fe3u,
    FX_ABOUT_ROW_MORE = 0x7fe4u,
    FX_ABOUT_ROW_BACK = 0x7fe5u,
    FX_ABOUT_READER_PREV = 0x7fe6u,
    FX_ABOUT_READER_NEXT = 0x7fe7u,
    FX_ABOUT_LOGO_OBJ = 0x7fd0u
};

enum {
    FX_ABOUT_DOC_OVERVIEW = 0u,
    FX_ABOUT_DOC_VERSION = 1u,
    FX_ABOUT_DOC_LICENSE = 2u,
    FX_ABOUT_DOC_CREDITS = 3u,
    FX_ABOUT_DOC_MORE = 4u,
    FX_ABOUT_DOC_COUNT = 5u
};

typedef struct {
    FxSceneCommand commands[2];
    _Alignas(4) uint8_t data[FX_ABOUT_LOGO_DATA_BYTES];
    FxDemoScene scene;
} FxAboutLogo;

typedef struct FxAboutState {
    FxNativeMenu menu;
    FxNativeMenu reader;
    FxNativeDisplay display;
    FxAboutLogo logo;
    FxTextPage work;
    uint16_t display_text[FX_TEXT_PAGE_UNITS];
    char doc_buf[FX_ABOUT_DOC_BYTES];
    uint32_t doc_kind, doc_bytes;
    uint32_t offset, next, history_len;
    uint32_t history[FX_ABOUT_HISTORY_MAX];
    uint32_t pending, ready, measuring, retry;
    _Atomic uint32_t initialized;
} FxAboutState;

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
            /* Non-premultiplied RGBA8 little-endian bytes: R, G, B, A. */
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
        FX_ABOUT_LOGO_SIZE,
        FX_ABOUT_LOGO_SIZE,
        FX_ABOUT_LOGO_SIZE * 4u,
        FX_SCENE_RGBA8,
        (uint32_t)sizeof(FxSceneImage),
        0u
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

static inline void fx_about_append_hex32(char *dst, uint32_t cap, uint32_t *pos, uint32_t value) {
    static const char hex[] = "0123456789abcdef";
    char buf[9];
    for (uint32_t i = 0u; i < 8u; ++i) buf[i] = hex[(value >> (28u - i * 4u)) & 0xfu];
    buf[8] = 0;
    fx_about_append(dst, cap, pos, buf);
}

static inline void fx_about_format_document(uint32_t kind, const char *model, const char *version,
                                            uint32_t record_identity, char *out, uint32_t cap, uint32_t *out_bytes) {
    uint32_t pos = 0u;
    if (out && cap) out[0] = 0;
    if (kind == FX_ABOUT_DOC_OVERVIEW) {
        fx_about_append(out, cap, &pos,
            "Fenestra v" FX_ABOUT_VERSION_STRING "\n"
            "Modular camera extension platform.\n\n"
            "Target: ");
        fx_about_append(out, cap, &pos, model ? model : "Unknown");
        fx_about_append(out, cap, &pos, " ");
        fx_about_append(out, cap, &pos, version ? version : "Unknown");
        fx_about_append(out, cap, &pos,
            "\nBadge: embedded 16x16 RGBA8 logo.\n\n"
            "Select Version & Target, License, Credits & Notice, or More for details.");
    } else if (kind == FX_ABOUT_DOC_VERSION) {
        fx_about_append(out, cap, &pos, "Fenestra Version: " FX_ABOUT_VERSION_STRING "\nTarget Model: ");
        fx_about_append(out, cap, &pos, model ? model : "Unknown");
        fx_about_append(out, cap, &pos, "\nFirmware Version: ");
        fx_about_append(out, cap, &pos, version ? version : "Unknown");
        fx_about_append(out, cap, &pos, "\nTarget Identity: 0x");
        fx_about_append_hex32(out, cap, &pos, record_identity);
        fx_about_append(out, cap, &pos,
            "\nLicense: PolyForm-Noncommercial-1.0.0\n"
            "Additional Permission: EXCEPTIONS.md\n"
            "Core ABI: checked at port load.\n"
            "Load Timing: cntpct_el0 instrumented.");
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
            "Required Notice: Fenestra (Copyright the Fenestra contributors). "
            "Not affiliated with or endorsed by Nikon or RED.\n\n"
            "No rights to Nikon or RED firmware, trademarks, or third-party materials are granted.\n\n"
            "PolyForm Noncommercial License 1.0.0 text is published by the PolyForm Project. "
            "The commercial photography permission is a separate grant in EXCEPTIONS.md.\n\n"
            "Contributors: placeholder for release acknowledgements.");
    } else {
        fx_about_append(out, cap, &pos,
            "More Information\n\n"
            "Extensible slot reserved for future release notes, diagnostics summaries, "
            "and localization acknowledgements.");
    }
    if (out_bytes) *out_bytes = pos;
}

static inline void fx_about_select_doc(FxAboutState *ab, uint32_t kind, const char *model,
                                       const char *version, uint32_t record_identity) {
    if (!ab) return;
    if (kind >= FX_ABOUT_DOC_COUNT) kind = FX_ABOUT_DOC_OVERVIEW;
    ab->doc_kind = kind;
    ab->offset = 0u;
    ab->next = 0u;
    ab->history_len = 0u;
    ab->pending = 1u;
    ab->ready = 0u;
    ab->retry = 0u;
    fx_about_format_document(kind, model, version, record_identity, ab->doc_buf, sizeof(ab->doc_buf), &ab->doc_bytes);
    uint32_t n = 0u;
    while (n < ab->doc_bytes && n < FX_TEXT_PAGE_UNITS - 1u) {
        ab->display_text[n] = (uint16_t)(uint8_t)ab->doc_buf[n];
        ++n;
    }
    ab->display_text[n] = 0u;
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
        /* Initial load retry: keep pending=1u so success does not push fake history. */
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
        /* Preserve the already-valid current page and button states on any step failure. */
        ab->pending = 0u;
        ab->retry = 0u;
    } else if (r == FX_BUSY || r == FX_STATE) {
        ab->pending = 1u;
        ab->retry = 1u;
    } else {
        /* Never fabricate ready=1 with offset=0, next=0 on a terminal initial error. */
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

static inline int fx_about_menu_text(const FxAboutState *ab, uint32_t offset, const uint16_t **text, uint32_t *bytes) {
    const uint16_t *v = u"";
    uint32_t n = 0u;
#define FX_AB_TXT(t) do { static const uint16_t x[] = u##t; v = x; n = (uint32_t)sizeof(x) - 2u; } while (0)
    switch (offset) {
    case 0u: FX_AB_TXT("About"); break;
    case 1u: FX_AB_TXT("Overview"); break;
    case 2u: FX_AB_TXT("Version & Target"); break;
    case 3u: FX_AB_TXT("License"); break;
    case 4u: FX_AB_TXT("Credits & Notice"); break;
    case 5u: FX_AB_TXT("More"); break;
    case 6u: FX_AB_TXT("Fenestra v" FX_ABOUT_VERSION_STRING); break;
    case 7u:
        if (ab) {
            const uint16_t *src = ab->measuring ? ab->work.text : ab->display_text;
            static const uint16_t blank[] = u" ";
            if (!src[0]) src = blank;
            uint32_t units = 0u;
            while (units < FX_TEXT_PAGE_UNITS - 1u && src[units]) ++units;
            *text = src;
            *bytes = units * 2u;
            return 1;
        }
        FX_AB_TXT(" ");
        break;
    default:
        return 0;
    }
#undef FX_AB_TXT
    *text = v;
    *bytes = n;
    return 1;
}

static inline FxResult fx_about_build_pages(FxAboutState *ab, const FxNativeMenuProfile *list_profile,
                                            const FxNativeDialogStyle *dialog, const FxNativeUiReaderProfile *reader_profile,
                                            uint32_t about_text_base, uint32_t prev_text_id, uint32_t next_text_id, uint32_t back_text_id,
                                            const uintptr_t row_actions[6], uintptr_t prev_action, uintptr_t next_action,
                                            const uintptr_t list_callbacks[5], const uintptr_t reader_callbacks[5]) {
    if (!ab || !list_profile || !dialog || !reader_profile || !row_actions || !list_callbacks || !reader_callbacks)
        return FX_ARGUMENT;
    if (atomic_load_explicit(&ab->initialized, memory_order_acquire)) return FX_OK;
    FxNativeMenuProfile about_prof = *list_profile;
    about_prof.back = FX_NATIVE_FENESTRA_PAGE;
    FxNativeEntry rows[FX_ABOUT_ROW_COUNT] = {
        {about_text_base + 1u, FX_ABOUT_ROW_OVERVIEW, 1u, 1u, row_actions[0], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 2u, FX_ABOUT_ROW_VERSION,  1u, 0u, row_actions[1], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 3u, FX_ABOUT_ROW_LICENSE,  1u, 0u, row_actions[2], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 4u, FX_ABOUT_ROW_CREDITS,  1u, 0u, row_actions[3], FX_NATIVE_ABOUT_READER_PAGE},
        {about_text_base + 5u, FX_ABOUT_ROW_MORE,     1u, 0u, row_actions[4], FX_NATIVE_ABOUT_READER_PAGE},
        {back_text_id,         FX_ABOUT_ROW_BACK,     0u, 0u, row_actions[5], FX_NATIVE_FENESTRA_PAGE}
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
    atomic_store_explicit(&ab->initialized, 1u, memory_order_release);
    return FX_OK;
}

#endif
