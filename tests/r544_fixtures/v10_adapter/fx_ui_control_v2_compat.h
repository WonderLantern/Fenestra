/* Track-C C5a UI control layout compatibility helper for Fenestra Audit Harness.
 *
 * Pre-C5a: FxUiControl had a legacy narrow layout alongside FxUiControlWide (672 B).
 * Post-C5a: FxUiControl is unified to the single canonical 672 B wide UTF-8 layout.
 * Include this header in v10_final UI test overlays after Track C C5a lands so
 * harnesses assert exact canonical struct sizing without weakening any field checks.
 */
#ifndef FX_UI_CONTROL_V2_COMPAT_H
#define FX_UI_CONTROL_V2_COMPAT_H

#include "fenestra_platform.h"
#include <stddef.h>
#include <stdint.h>

#ifdef FX_UI_CONTROL_CANONICAL_BYTES
#define FX_TEST_UI_CONTROL_BYTES FX_UI_CONTROL_CANONICAL_BYTES
#else
#define FX_TEST_UI_CONTROL_BYTES ((uint32_t)sizeof(FxUiControl))
#endif

static inline int fx_test_ui_control_is_unified_672(void) {
    return sizeof(FxUiControl) == 672u;
}

#endif
