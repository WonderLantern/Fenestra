#include "fenestra_native_modules.h"
#include "fenestra_native_namespace.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_memory.h"
#include "fenestra_port_card_shim.h"

static int32_t module_open_read(uintptr_t op,const char *p) {
    int32_t fd=((int32_t (*)(const char *,uint32_t,uint32_t))op)(p,0u,0u);
    if(fd<0) {
        uint32_t err=(uint32_t)fd;
        if(err==UINT32_C(0x80001001) || err==UINT32_C(0x80000010)) {
            char alt[96];
            if(fx_port_disabled_to_off(p,alt,sizeof(alt))) {
                int32_t fd2=((int32_t (*)(const char *,uint32_t,uint32_t))op)(alt,0u,0u);
                if(fd2>=0 || err==UINT32_C(0x80001001))return fd2;
            }
        }
    }
    return fd;
}
static uint32_t module_rename_raw(uintptr_t rn,const char *a,const char *b) {
    uint32_t r=((uint32_t (*)(const char *,const char *))rn)(a,b);
    if(!r)return 0u;
    char aalt[96],balt[96];
    int ao=fx_port_disabled_to_off(a,aalt,sizeof(aalt));
    int bo=fx_port_disabled_to_off(b,balt,sizeof(balt));
    if((ao || bo) && (r==UINT32_C(0x80001001) || (r==UINT32_C(0x80000010) && ao)))
        return ((uint32_t (*)(const char *,const char *))rn)(ao?aalt:a,bo?balt:b);
    return r;
}
static uintptr_t function(const FxNativeModules *m,const char *name) {
    const FxPlatform *p=m->manager.ui.platform;
    for(uint32_t i=0;i<p->count;++i) {
        const char *n=p->bindings[i].name;uint32_t j=0;
        while(n[j] && name[j] && n[j]==name[j])++j;
        if(!n[j] && !name[j] && p->bindings[i].kind==FX_BIND_FUNCTION)return (uintptr_t)p->bindings[i].address;
    }
    return 0;
}
static int path(char out[96],const char *file) {
    if(!fx_service_name(file,FX_MODULE_FILE_BYTES,1))return 0;
    memset(out,0,96u);memcpy(out,"A:\\FENESTRA\\",12u);out[0]=fx_port_active_drive();uint32_t n=0;
    while(n<FX_MODULE_FILE_BYTES && file[n])++n;
    memcpy(out+12u,file,n+1u);return 1;
}
static FxResult open_directory(void *ctx) {
    FxNativeModules *m=ctx;if(m->poisoned)return FX_CLOSE;
    m->directory=-1;
    uintptr_t fn=function(m,"camera.card.directory.open");if(!fn)return FX_CAPABILITY;
    char dir[16]="A:\\FENESTRA";dir[0]=fx_port_active_drive();
    uint32_t r=((uint32_t (*)(const char *,int32_t *))fn)(dir,&m->directory);
    return r==UINT32_C(0x80000010)?FX_EMPTY:r || m->directory<0?FX_IO:FX_OK;
}
static uint32_t u32(const uint8_t *p){return (uint32_t)p[0]|(uint32_t)p[1]<<8|(uint32_t)p[2]<<16|(uint32_t)p[3]<<24;}
static FxResult next_directory(void *ctx,FxModuleDirectoryEntry *out) {
    FxNativeModules *m=ctx;uint8_t data[0x220] __attribute__((aligned(8)))={0};
    uintptr_t fn=function(m,"camera.card.directory.next");if(!fn)return FX_CAPABILITY;
    uint32_t r=((uint32_t (*)(int32_t,void *))fn)(m->directory,data);
    if(r==UINT32_C(0x80000030))return FX_EMPTY;
    if(r)return FX_IO;
    /* Translate FAT32 8.3 <stem>.off -> <stem>.wlm.disabled strictly inside
     * the module catalog enumeration (A:\FENESTRA), leaving public card.files raw. */
    fx_port_translate_module_dirent(data);
    memset(out,0,sizeof(*out));out->attributes=data[0x20e];out->bytes=(uint64_t)u32(data+0x218)|(uint64_t)u32(data+0x21c)<<32;
    /* Decode UTF-16LE directory entry to UTF-8 up to FX_MODULE_FILE_BYTES-1
     * bytes (63 B; SL-32), never silently truncating into a colliding name. */
    uint32_t out_n=0u;
    for(uint32_t i=0;i<256u;++i) {
        uint32_t ch=(uint32_t)data[14u+2u*i]|(uint32_t)data[15u+2u*i]<<8;
        if(!ch) {
            if(!i)for(uint32_t j=0;j<13u && data[j];++j) {
                if(data[j]>127u){out->name[0]=0;break;}
                out->name[j]=(char)(data[j]>='A' && data[j]<='Z'?data[j]+32:data[j]);
            }
            return FX_OK;
        }
        uint32_t cp=ch;
        if(ch>=0xd800u && ch<=0xdbffu) {
            if(i+1u>=256u){out->name[0]=0;return FX_OK;}
            uint32_t lo=(uint32_t)data[14u+2u*(i+1u)]|(uint32_t)data[15u+2u*(i+1u)]<<8;
            if(lo<0xdc00u || lo>0xdfffu){out->name[0]=0;return FX_OK;}
            cp=0x10000u+(((ch-0xd800u)<<10)|(lo-0xdc00u));
            ++i;
        } else if(ch>=0xdc00u && ch<=0xdfffu) {
            out->name[0]=0;return FX_OK;
        }
        if(cp<0x80u) {
            if(out_n+1u>=FX_MODULE_FILE_BYTES){out->name[0]=0;return FX_OK;}
            if(cp>='A' && cp<='Z')cp+=32u;
            out->name[out_n++]=(char)cp;
        } else if(cp<0x800u) {
            if(out_n+2u>=FX_MODULE_FILE_BYTES){out->name[0]=0;return FX_OK;}
            out->name[out_n++]=(char)(0xc0u|(cp>>6));
            out->name[out_n++]=(char)(0x80u|(cp&0x3fu));
        } else if(cp<0x10000u) {
            if(out_n+3u>=FX_MODULE_FILE_BYTES){out->name[0]=0;return FX_OK;}
            out->name[out_n++]=(char)(0xe0u|(cp>>12));
            out->name[out_n++]=(char)(0x80u|((cp>>6)&0x3fu));
            out->name[out_n++]=(char)(0x80u|(cp&0x3fu));
        } else {
            if(out_n+4u>=FX_MODULE_FILE_BYTES){out->name[0]=0;return FX_OK;}
            out->name[out_n++]=(char)(0xf0u|(cp>>18));
            out->name[out_n++]=(char)(0x80u|((cp>>12)&0x3fu));
            out->name[out_n++]=(char)(0x80u|((cp>>6)&0x3fu));
            out->name[out_n++]=(char)(0x80u|(cp&0x3fu));
        }
    }
    out->name[0]=0;return FX_OK;
}
static FxResult close_directory(void *ctx) {
    FxNativeModules *m=ctx;uintptr_t fn=function(m,"camera.card.directory.close");if(!fn)return FX_CAPABILITY;
    uint32_t r=((uint32_t (*)(int32_t))fn)(m->directory);m->directory=-1;
    if(r)m->poisoned=1u;
    return r?FX_CLOSE:FX_OK;
}
static FxResult read_module(void *ctx,const char *file,uint8_t *out,uint32_t capacity,uint32_t *bytes) {
    FxNativeModules *m=ctx;char name[96];*bytes=0;
    if(m->poisoned)return FX_CLOSE;
    if(!path(name,file) || !capacity || capacity>FX_NATIVE_MODULE_PACKAGE_LIMIT+1u)return FX_ARGUMENT;
    uintptr_t op=function(m,"camera.card.open"),rd=function(m,"camera.card.read"),cl=function(m,"camera.card.close");
    if(!op || !rd || !cl)return FX_CAPABILITY;
    int32_t fd=module_open_read(op,name);
    FxCapacityClaim claim=fx_file_observe_open(m->file_observer,fd);if(fd<0)return FX_IO;
    uint32_t error=0,calls=0;
    while(*bytes<capacity) {
        if(++calls>FX_READ_CALL_LIMIT*64u){error=1u;break;}
        uint32_t done=0,room=capacity-*bytes;
        error=((uint32_t (*)(int32_t,void *,uint32_t,uint32_t *))rd)(fd,out+*bytes,room,&done);
        if(error || done>room){error=1u;break;}
        *bytes+=done;if(!done)break;
    }
    uint32_t closed=((uint32_t (*)(int32_t))cl)(fd);
    fx_file_observe_close(m->file_observer,&claim,closed);
    if(closed)m->poisoned=1u;
    return closed?FX_CLOSE:error?FX_IO:FX_OK;
}
static FxResult rename_module(void *ctx,const char *from,const char *to) {
    FxNativeModules *m=ctx;char a[96],b[96];
    if(m->poisoned)return FX_CLOSE;
    if(!path(a,from) || !path(b,to))return FX_ARGUMENT;
    uintptr_t op=function(m,"camera.card.open"),cl=function(m,"camera.card.close"),rn=function(m,"camera.card.rename");
    if(!op || !cl || !rn)return FX_CAPABILITY;
    int32_t fd=module_open_read(op,b);
    FxCapacityClaim claim=fx_file_observe_open(m->file_observer,fd);
    if(fd>=0) {
        uint32_t closed=((uint32_t (*)(int32_t))cl)(fd);fx_file_observe_close(m->file_observer,&claim,closed);
        if(closed){m->poisoned=1u;return FX_CLOSE;}
        return FX_INTEGRITY; /* Never replace an existing destination. */
    }
    if((uint32_t)fd!=UINT32_C(0x80000010) && (uint32_t)fd!=UINT32_C(0x80001001))return FX_IO;
    uint32_t r=module_rename_raw(rn,a,b);
    if(r==UINT32_C(0x80001001))return FX_ARGUMENT;
    if(r){m->poisoned=1u;return FX_CLOSE;}
    /* Verify the on-card metadata, not just the native return code. */
    fd=module_open_read(op,a);
    claim=fx_file_observe_open(m->file_observer,fd);
    if(fd>=0){uint32_t closed=((uint32_t (*)(int32_t))cl)(fd);fx_file_observe_close(m->file_observer,&claim,closed);m->poisoned=1u;return FX_CLOSE;}
    if((uint32_t)fd!=UINT32_C(0x80000010)){m->poisoned=1u;return FX_CLOSE;}
    fd=module_open_read(op,b);
    claim=fx_file_observe_open(m->file_observer,fd);
    if(fd<0){m->poisoned=1u;return FX_CLOSE;}
    uint32_t closed=((uint32_t (*)(int32_t))cl)(fd);fx_file_observe_close(m->file_observer,&claim,closed);
    if(closed){m->poisoned=1u;return FX_CLOSE;}
    return FX_OK;
}
static uint32_t current(void *context,const char *id){(void)context;return fx_native_module_loaded(id);}
static void *allocate_index(void *context,uint32_t bytes){return ((FxNativeModules *)context)->allocate_index(bytes);}
static void release_index(void *context,void *allocation){((FxNativeModules *)context)->release_index(allocation);}
FxResult fx_native_modules_init(FxNativeModules *m,const FxPlatform *p,const FxNativeMenuProfile *profile,
    void *(*allocate)(uint32_t),uint32_t texts,uint32_t rows,const uintptr_t callbacks[5],int active) {
    if(!m || !p || !allocate)return FX_ARGUMENT;
    memset(m,0,sizeof(*m));m->directory=-1;m->allocate_index=allocate;
    for(uint32_t i=0;i<p->count;++i)if(p->bindings[i].kind==FX_BIND_FUNCTION && p->bindings[i].abi==FX_CALL_U64_8 &&
        !memcmp(p->bindings[i].name,"rtos.memory.release",20u))
        m->release_index=(void (*)(void *))(uintptr_t)p->bindings[i].address;
    if(!m->release_index)return FX_CAPABILITY;
    FxModuleManagerIO io={{m,open_directory,next_directory,close_directory,read_module},rename_module,m,current,
        {m,allocate_index,release_index},FX_MODULE_INDEX_BUDGET};
    FxResult r=fx_module_manager_init(&m->manager,p,&io,active);if(r!=FX_OK)return r;
    r=fx_native_ui_init(&m->ui,&m->manager.ui,profile,allocate,FX_NATIVE_MANAGER_PAGE_BASE,texts,rows,
        fx_native_ui_actions,fx_native_ui_options,callbacks);
    if(r==FX_OK)m->ui.input_ready=fx_native_modules_input;
    return r;
}
FxResult fx_native_modules_open(FxNativeModules *m){
    if(!m)return FX_ARGUMENT;
    FxResult r=fx_module_manager_scan(&m->manager);
    fx_native_ui_refresh_owner(&m->manager.ui);return r;
}
void fx_native_modules_input(FxNativeUi *ui) {
    if(!ui)return;
    FxNativeModules *m=(FxNativeModules *)((uint8_t *)ui - offsetof(FxNativeModules,ui));
    fx_module_manager_tick(&m->manager);
    fx_native_ui_refresh_owner(&m->manager.ui);
}
/* Read-only layout for host observation; no function, address or result is
 * written by the emulator. The production menu does not consume this table. */
const uint32_t fx_native_modules_metadata[]={0x46584d47u,2u,sizeof(FxNativeModules),
    offsetof(FxModuleManager,entries),offsetof(FxModuleManager,count),offsetof(FxModuleManager,scanned),
    offsetof(FxModuleManager,error),offsetof(FxModuleManager,activated),offsetof(FxModuleManager,loading),
    sizeof(FxManagedModule),offsetof(FxManagedModule,present),offsetof(FxManagedModule,enabled),
    offsetof(FxManagedModule,current),offsetof(FxManagedModule,valid),offsetof(FxManagedModule,file),
    offsetof(FxPlatformOwner,control_count),offsetof(FxPlatformOwner,controls),offsetof(FxPlatformOwner,owner),
    sizeof(FxUiControl),offsetof(FxUiControl,label),offsetof(FxUiControl,text),offsetof(FxUiControl,kind)};
