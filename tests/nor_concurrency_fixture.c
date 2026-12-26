#include "fenestra_nor.h"
#include <assert.h>
#ifdef _WIN32
#include <windows.h>
#define YIELD() SwitchToThread()
#else
#include <pthread.h>
#include <sched.h>
#define YIELD() sched_yield()
#endif

typedef struct {
    FxNorStore store;
    FxNorSnapshot *snapshot;
    _Atomic uint32_t *start,done;
    FxResult result;
} Worker;
static void run(Worker *w) {
    for(uint32_t n=1u;n<=1000u;++n) {
        while(atomic_load_explicit(w->start,memory_order_acquire)!=n)YIELD();
        uint64_t revision;
        w->result=fx_nor_store_publish(&w->store,1u,w->snapshot,&revision);
        atomic_store_explicit(&w->done,n,memory_order_release);
    }
}
#ifdef _WIN32
static DWORD WINAPI start_thread(void *p) {run(p);return 0;}
#else
static void *start_thread(void *p) {run(p);return NULL;}
#endif
static FxResult unused(void *c,uint64_t at,void *p,uint32_t n,uint32_t *actual) {
    (void)c;(void)at;(void)p;(void)n;(void)actual;assert(0);return FX_IO;
}
int main(void) {
    const FxOverlayRangeIO io={NULL,unused};
    const FxNorView view={.original=io,.bytes=4096u};
    FxNorSnapshot snapshot={.view=&view};
    _Atomic uint32_t start=0u;
    Worker workers[2]={0};
#ifdef _WIN32
    HANDLE threads[2];
#else
    pthread_t threads[2];
#endif
    for(uint32_t i=0u;i<2u;++i) {
        workers[i].snapshot=&snapshot;workers[i].start=&start;
#ifdef _WIN32
        threads[i]=CreateThread(NULL,0u,start_thread,workers+i,0u,NULL);assert(threads[i]);
#else
        assert(!pthread_create(threads+i,NULL,start_thread,workers+i));
#endif
    }
    for(uint32_t n=1u;n<=1000u;++n) {
        for(uint32_t i=0u;i<2u;++i)assert(fx_nor_store_init(&workers[i].store,io,0u,4096u)==FX_OK);
        atomic_store_explicit(&start,n,memory_order_release);
        for(uint32_t i=0u;i<2u;++i)
            while(atomic_load_explicit(&workers[i].done,memory_order_acquire)!=n)YIELD();
        assert((workers[0].result==FX_OK && workers[1].result==FX_STATE) ||
               (workers[1].result==FX_OK && workers[0].result==FX_STATE));
        FxNorStore *winner=workers[0].result==FX_OK?&workers[0].store:&workers[1].store;
        assert(winner->snapshots==&snapshot && snapshot.store==winner);
        uint64_t revision;
        assert(fx_nor_store_publish(winner,2u,NULL,&revision)==FX_OK);
        assert(fx_nor_store_collect(winner,&snapshot)==FX_OK && !snapshot.store);
    }
    for(uint32_t i=0u;i<2u;++i) {
#ifdef _WIN32
        assert(WaitForSingleObject(threads[i],5000u)==WAIT_OBJECT_0);assert(CloseHandle(threads[i]));
#else
        assert(!pthread_join(threads[i],NULL));
#endif
    }
    return 0;
}
