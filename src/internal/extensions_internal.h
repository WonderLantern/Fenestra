#ifndef FENESTRA_INTERNAL_EXTENSIONS_H
#define FENESTRA_INTERNAL_EXTENSIONS_H
#include "fenestra_extensions.h"
#include "fenestra_memory.h"
#include "fenestra_native_context.h"
#include "fenestra_time.h"

typedef struct Provider Provider;
struct Provider {
    Provider *next;
    FxPlatformOwner *owner;
    uint64_t token, features;
    uint32_t version;
    char name[64];
    void *context;
    FxProviderCall call;
    _Atomic uint32_t active, calls;
};
typedef struct Stream Stream;
struct Stream {
    Stream *next;
    FxPlatformOwner *owner;
    FxStreamInfo info;
};
typedef struct Timer Timer;
struct Timer {
    Timer *next;
    FxTimerInfo info;
    uint32_t released;
};
typedef struct Client Client;
struct Client {
    Client *next;
    FxExtensionDomain *domain;
    FxPlatformOwner *owner;
    Timer *timers;
    uint64_t now, next_log, oldest_log, dropped;
    FxLogRecord *logs;
    uint32_t log_capacity, timers_armed, closed;
    _Atomic uint32_t lock;
};
struct FxExtensionDomain {
    FxIndexMemory memory;
    uint32_t budget;
    _Atomic uint32_t used;
    uint64_t next;
    Provider *providers;
    Stream *streams;
    _Atomic(Client *) clients;
    _Atomic uint64_t revision;
    _Atomic uint32_t lock;
};

/* Core-internal extension helpers (prefixed fxi_ so Core PIE export extraction
 * excludes them and core_abi_sha256 remains unchanged). */
void fxi_ext_changed(FxExtensionDomain *d);
int fxi_ext_equal(const char *a, const char *b);
int fxi_ext_name_valid(const char *s);
int fxi_ext_lock(_Atomic uint32_t *p);
void fxi_ext_unlock(_Atomic uint32_t *p);
void *fxi_ext_allocate_unlocked(FxExtensionDomain *d, uint32_t bytes);
void fxi_ext_release_unlocked(FxExtensionDomain *d, void *p, uint32_t bytes);
FxResult fxi_ext_client(FxExtensionDomain *d, FxPlatformOwner *o, Client **out);

/* Provider sub-domain (src/extensions_providers.c). */
FxResult fxi_ext_handle_providers(FxExtensionDomain *d, FxPlatformOwner *o, Client *c,
                                  const FxServiceRequest *q, FxServiceReply *a, int *unlocked_out);

/* Streams, logs, and timers sub-domain (src/extensions_streams.c). */
FxResult fxi_ext_handle_streams(Client *c, const FxServiceRequest *q, FxServiceReply *a);
FxResult fxi_ext_handle_logs(Client *c, const FxServiceRequest *q, FxServiceReply *a);
FxResult fxi_ext_handle_times(Client *c, const FxServiceRequest *q, FxServiceReply *a);
#endif
