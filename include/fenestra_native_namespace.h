#ifndef FENESTRA_NATIVE_NAMESPACE_H
#define FENESTRA_NATIVE_NAMESPACE_H
/* Nikon page IDs include menus, dialogs and shooting pages in one namespace.
 * Every supported immutable profile checks the entire native range at build.
 */
#define FX_NATIVE_FENESTRA_PAGE 0x7000u
#define FX_NATIVE_WONDER_PAGE 0x7001u
#define FX_NATIVE_ABOUT_PAGE 0x7002u
#define FX_NATIVE_ABOUT_READER_PAGE 0x7003u
#define FX_NATIVE_MODULE_PAGE_BASE 0x7100u
#define FX_NATIVE_MANAGER_PAGE_BASE 0x704au
#define FX_NATIVE_STARTUP_AUTO_PAGE 0x705cu
#define FX_NATIVE_APPLICATION_PAGE_BASE 0x7080u
#define FX_NATIVE_UI_OWNERS 512u
#define FX_NATIVE_EXTENSION_PAGE_LIMIT 0x9500u
/* Dynamic namespace base helper (SL-32): computes a collision-free page base
 * above any camera's highest stock page ID (aligned to 0x100, min 0x7000). */
static inline uint32_t fx_native_namespace_base(uint32_t max_stock_page) {
    uint32_t aligned = (max_stock_page + 0x1ffu) & ~0xffu;
    return aligned > FX_NATIVE_FENESTRA_PAGE ? aligned : FX_NATIVE_FENESTRA_PAGE;
}
#endif
