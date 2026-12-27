#include "fenestra_safe_format.h"
#include "fenestra_core_runtime.h"
#include "fenestra_port_services.h"

extern int fx_port_safe_format_enabled(void);

int fx_card_port_safe_format(const char *drive, uint32_t *status_out) {
    const FxPortServicesV4 *svc = fx_core_services();
    const FxPortSafeFormatSpec *sp = svc ? svc->safe_format : 0;
    if (!sp || !sp->allocate || !sp->release || !sp->dir_open || !sp->dir_next ||
        !sp->dir_close || !sp->unlink || !sp->rmdir || !sp->mkdir || !sp->setattr)
        return 0;
    FxSafeFormatIO io = {
        .enabled = fx_port_safe_format_enabled,
        .allocate = (void *(*)(uint32_t, uint32_t))sp->allocate,
        .release = (void (*)(void *))sp->release,
        .dir_open = (uint32_t (*)(const char *, int32_t *))sp->dir_open,
        .dir_next = (uint32_t (*)(int32_t, void *))sp->dir_next,
        .dir_close = (uint32_t (*)(int32_t))sp->dir_close,
        .unlink = (uint32_t (*)(const char *))sp->unlink,
        .rmdir = (uint32_t (*)(const char *))sp->rmdir,
        .mkdir = (uint32_t (*)(const char *))sp->mkdir,
        .setattr = (uint32_t (*)(const char *, uint32_t))sp->setattr,
        .media_dirs = sp->media_dirs,
        .media_dir_count = sp->media_dir_count,
        .boot_drive = sp->boot_drive ? (char)sp->boot_drive : 'A',
    };
    return fx_safe_format_handle(&io, drive, status_out);
}
