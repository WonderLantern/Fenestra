#include "fenestra_services.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static FxServiceOwner o;
static FxServiceRequest q;
static FxServiceReply a,b;
static unsigned char region[256],oracle[256],previous[256];
static uint32_t id;
static unsigned sequence,seed;
static void start(unsigned op,unsigned bytes){memset(&q,0,sizeof q);q.operation=op;q.bytes=bytes;q.sequence=++sequence;q.generation=1;memset(q.data+bytes,0x5a,FX_SERVICE_BYTES-bytes);}
static void run(void){
 memset(&a,0xab,sizeof a);FxResult r=fx_service_dispatch(&o,&q,&a);assert(r==FX_OK);
 uint32_t revision=o.revision,patches=o.patch_count,committed=o.patch_committed;
 memcpy(previous,region,sizeof region);
 // Inactive caller-owned suffix differs while semantic request and sequence remain identical.
 for(unsigned i=q.bytes;i<FX_SERVICE_BYTES;i++)q.data[i]=(unsigned char)(i*13u+seed+1);
 memset(&b,0xcd,sizeof b);assert(fx_service_dispatch(&o,&q,&b)==FX_OK);
 assert(!memcmp(&a,&b,offsetof(FxServiceReply,data)+a.bytes));
 assert(o.revision==revision&&o.patch_count==patches&&o.patch_committed==committed&&!memcmp(previous,region,sizeof region));
 for(unsigned i=a.bytes;i<FX_SERVICE_BYTES;i++){assert(a.data[i]==0xab);assert(b.data[i]==0xcd);}
 assert(!memcmp(oracle,region,sizeof region));
}
int main(void){
 for(seed=0;seed<900;seed++){
  sequence=0;fx_service_init(&o,seed+1,1,FX_SDK_QUERY|FX_SDK_MEMORY,(FxServiceBackend){0});
  for(unsigned i=0;i<256;i++)oracle[i]=region[i]=(unsigned char)(i*7^seed);
  assert(fx_service_region(&o,"synthetic",region,sizeof region,FX_REGION_READ|FX_REGION_WRITE|FX_REGION_PATCH,&id)==FX_OK);
  unsigned n=1+seed%64,off=seed%(256-n+1);
  start(FX_S_QUERY,0);run();assert(a.value[0]==(FX_SDK_QUERY|FX_SDK_MEMORY));
  start(FX_S_LOG,seed%127);for(unsigned i=0;i<q.bytes;i++)q.data[i]='a'+i%26;run();assert(!memcmp(o.last_log,q.data,q.bytes)&&o.last_log[q.bytes]==0);
  start(FX_S_REGION_INFO,0);run();assert(a.value[0]==id&&a.value[1]==256&&a.bytes==32);
  start(FX_S_READ,0);q.arg[0]=id;q.arg[1]=off;q.arg[2]=n;run();assert(a.bytes==n&&!memcmp(a.data,oracle+off,n));
  start(FX_S_WRITE,n);q.arg[0]=id;q.arg[1]=off;q.arg[2]=n;for(unsigned i=0;i<n;i++)q.data[i]=oracle[off+i]^0x55;memcpy(oracle+off,q.data,n);run();
  start(FX_S_PATCH_PREPARE,2*n);q.arg[0]=id;q.arg[1]=off;q.arg[2]=n;memcpy(q.data,oracle+off,n);for(unsigned i=0;i<n;i++)q.data[n+i]=oracle[off+i]^0xaa;run();assert(o.patch_count==1&&!o.patch_committed);
  start(FX_S_PATCH_COMMIT,0);q.arg[0]=o.revision;for(unsigned i=0;i<n;i++)oracle[off+i]^=0xaa;run();assert(o.patch_committed);
  start(FX_S_PATCH_RESTORE,0);for(unsigned i=0;i<n;i++)oracle[off+i]^=0xaa;run();assert(!o.patch_committed&&!o.patch_count);
 }
 printf("PASS 7200 legal compact IPC operations and changed inactive suffix exact cached replay/canary/no-side-effect checks across 900 owners\n");
}
