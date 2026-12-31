#include "fenestra_services.h"
#include "fenestra_platform.h"

static uint32_t g_seq = 0u;

int fenestra_module_entry(const FxServiceModule *api) {
    if (!api || !api->exchange) return -1;
    FxServiceExchange *ex = api->exchange;
    ++g_seq;
    for (uint32_t i = 0u; i < sizeof(ex->request); ++i) ((uint8_t *)&ex->request)[i] = 0u;
    ex->request.sequence = g_seq;
    ex->request.generation = api->generation;
    if (api->event == FX_EVENT_STOP) {
        ex->request.operation = FX_S_LIFECYCLE;
        ex->request.arg[0] = FX_LIFE_FINISH;
    } else if (g_seq == 1u) {
        ex->request.operation = FX_S_LIFECYCLE;
        ex->request.arg[0] = FX_LIFE_CONFIGURE;
        ex->request.arg[1] = FX_MODULE_SERVICE;
    } else {
        ex->request.operation = FX_S_EVENT;
    }
    return 0;
}
