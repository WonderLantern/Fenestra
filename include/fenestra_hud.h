#ifndef FENESTRA_HUD_H
#define FENESTRA_HUD_H
#include "fenestra_scene.h"
#include <stdint.h>

/* Interactive shooting HUD graphics & input protocol (ROAD-03).
 * Compiles z-ordered HUD layers and shooting telemetry widgets onto FxScene
 * commands while keeping touch hit-testing and dial/key focus completely
 * decoupled from Nikon's ordinary Setup menu widget model. Optional SDK
 * library; zero Core arena cost. */
#define FX_HUD_ABI          1u
#define FX_HUD_MAX_LAYERS   8u
#define FX_HUD_MAX_WIDGETS  128u
#define FX_HUD_LABEL_MAX    96u
#define FX_HUD_BINS_MAX     256u

enum {
    FX_HUD_LAYER_UNDERLAY = 0u, /* Framing guides, crop masks, safe areas */
    FX_HUD_LAYER_METERS   = 1u, /* Histograms, audio/battery/buffer meters */
    FX_HUD_LAYER_WIDGETS  = 2u, /* Interactive touch/dial HUD buttons & badges */
    FX_HUD_LAYER_ALERT    = 3u  /* High-priority warnings & focus indicators */
};

enum {
    FX_HUD_RECT = 1u,
    FX_HUD_LABEL,
    FX_HUD_BAR,
    FX_HUD_HISTOGRAM,
    FX_HUD_IMAGE,
    FX_HUD_BUTTON
};

enum {
    FX_HUD_FLAG_VISIBLE   = 1u << 0,
    FX_HUD_FLAG_ENABLED   = 1u << 1,
    FX_HUD_FLAG_FOCUSABLE = 1u << 2,
    FX_HUD_FLAG_VERTICAL  = 1u << 3,
    FX_HUD_FLAG_FILLED    = 1u << 4
};

enum {
    FX_HUD_INPUT_TOUCH_DOWN = 1u,
    FX_HUD_INPUT_TOUCH_UP,
    FX_HUD_INPUT_KEY_NEXT,
    FX_HUD_INPUT_KEY_PREV,
    FX_HUD_INPUT_DIAL_STEP,
    FX_HUD_INPUT_KEY_ACTIVATE,
    FX_HUD_INPUT_KEY_DISMISS,
    FX_HUD_INPUT_TOUCH_CANCEL
};

enum {
    FX_HUD_ACTION_NONE = 0u,
    FX_HUD_ACTION_FOCUS,
    FX_HUD_ACTION_ACTIVATE,
    FX_HUD_ACTION_DIAL,
    FX_HUD_ACTION_DISMISS
};

typedef struct {
    uint32_t id;
    uint16_t kind;
    uint16_t layer;
    uint16_t x, y, w, h;
    uint16_t border_px;
    uint16_t scale;
    uint32_t flags;
    uint32_t fg_rgb;
    uint32_t bg_rgb;
    uint32_t focus_rgb;
    uint32_t value;       /* FX_HUD_BAR: 0..max_value; FX_HUD_IMAGE: FxSceneImage data offset */
    uint32_t max_value;   /* FX_HUD_BAR: scale denominator; FX_HUD_HISTOGRAM: bin count (<=64) */
    uint32_t peak_value;  /* FX_HUD_BAR: optional peak marker (0 = none) */
    char label[FX_HUD_LABEL_MAX];
    uint8_t bins[FX_HUD_BINS_MAX]; /* FX_HUD_HISTOGRAM: normalized 0..255 heights */
} FxHudWidget;

typedef struct {
    uint32_t abi;
    uint32_t bytes;
    uint32_t width;
    uint32_t height;
    uint32_t revision;        /* Visual dirty revision (increments on any visual/value/focus/press change) */
    uint32_t layout_revision; /* Structural/interactive/opaque layout epoch (unaffected by telemetry value updates or press highlight) */
    uint32_t gesture_revision;/* Revision captured on TOUCH_DOWN while pressed_id != 0 */
    uint32_t gesture_layout;  /* layout_revision captured on TOUCH_DOWN while pressed_id != 0 */
    uint32_t focused_id;
    uint32_t pressed_id;
    uint32_t count;
    uint32_t clear_enabled;
    uint32_t clear_rgb;
    FxHudWidget widgets[FX_HUD_MAX_WIDGETS];
} FxHudDocument;

typedef struct {
    uint32_t kind;
    uint32_t revision; /* 0 = ignore revision fence; nonzero matches doc->revision (or, for TOUCH_UP/TOUCH_CANCEL of an active gesture with unchanged layout_revision, gesture_revision or doc->revision) */
    uint16_t x, y;
    int32_t delta;
} FxHudInput;

typedef struct {
    uint32_t kind;
    uint32_t widget_id;
    uint32_t revision;
    int32_t delta;
} FxHudAction;

FxResult fx_hud_init(FxHudDocument *doc, uint32_t width, uint32_t height);
void fx_hud_clear(FxHudDocument *doc);
/* Sets the leading FX_SCENE_CLEAR background color (enabled=0 emits a transparent
 * clear with rgb=0 and scale=FX_SCENE_CLEAR_TRANSPARENT so live viewfinder video
 * stays visible while satisfying fx_scene_validate()'s leading-CLEAR invariant). */
void fx_hud_set_background(FxHudDocument *doc, int enabled, uint32_t rgb);
FxResult fx_hud_upsert(FxHudDocument *doc, const FxHudWidget *widget);
FxResult fx_hud_remove(FxHudDocument *doc, uint32_t id);
FxResult fx_hud_set_visible(FxHudDocument *doc, uint32_t id, int visible);
FxResult fx_hud_set_focus(FxHudDocument *doc, uint32_t id);
FxResult fx_hud_compile(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *count_out);
/* Extended compiler (SL-20): emits FX_SCENE_TEXT_UTF8 records into data_buf for
 * any non-ASCII/CJK/Unicode label instead of dropping non-ASCII characters. */
FxResult fx_hud_compile_ex(const FxHudDocument *doc, FxSceneCommand *out, uint32_t capacity, uint32_t *count_out,
                           uint8_t *data_buf, uint32_t data_capacity, uint32_t *data_bytes_out);
FxResult fx_hud_handle_input(FxHudDocument *doc, const FxHudInput *input, FxHudAction *action_out);

#endif
