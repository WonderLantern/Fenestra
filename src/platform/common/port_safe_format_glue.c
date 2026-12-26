#include "fenestra_safe_format.h"
#include "card_port_generated_data.h"

extern int fx_port_safe_format_enabled(void);

static const char *const fx_port_media_dirs[] = FX_PORT_SF_MEDIA_DIRS;

static const FxSafeFormatIO fx_port_safe_format_io = {
    .enabled = fx_port_safe_format_enabled,
    .allocate = (void *(*)(uint32_t, uint32_t))(uintptr_t)FX_PORT_SF_ALLOC,
    .release = (void (*)(void *))(uintptr_t)FX_PORT_SF_RELEASE,
    .dir_open = (uint32_t (*)(const char *, int32_t *))(uintptr_t)FX_PORT_SF_DIR_OPEN,
    .dir_next = (uint32_t (*)(int32_t, void *))(uintptr_t)FX_PORT_SF_DIR_NEXT,
    .dir_close = (uint32_t (*)(int32_t))(uintptr_t)FX_PORT_SF_DIR_CLOSE,
    .unlink = (uint32_t (*)(const char *))(uintptr_t)FX_PORT_SF_UNLINK,
    .rmdir = (uint32_t (*)(const char *))(uintptr_t)FX_PORT_SF_RMDIR,
    .mkdir = (uint32_t (*)(const char *))(uintptr_t)FX_PORT_SF_MKDIR,
    .setattr = (uint32_t (*)(const char *, uint32_t))(uintptr_t)FX_PORT_SF_SETATTR,
    .media_dirs = fx_port_media_dirs,
    .media_dir_count = (uint32_t)(sizeof(fx_port_media_dirs) / sizeof(fx_port_media_dirs[0])),
    .boot_drive = FX_PORT_SF_BOOT_DRIVE,
};

int fx_card_port_safe_format(const char *drive, uint32_t *status_out) {
    return fx_safe_format_handle(&fx_port_safe_format_io, drive, status_out);
}
