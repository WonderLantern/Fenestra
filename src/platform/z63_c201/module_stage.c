#include "module_stage.h"
#include "fenestra_memory.h"
#include "platform_port_profile.h"
#include "fenestra_port_card_shim.h"
/* Independently pinned C2.01 MAIN identity; intentionally not the ZR identity. */
static const uint8_t target[32]={
    0xd7,0x8e,0x4d,0x03,0x58,0xf5,0x50,0xd9,0xf3,0xa3,0xa9,0xda,0x3a,0x8b,0xee,0xe3,
    0x14,0xa3,0xb9,0x0d,0xe8,0xbc,0xc1,0x31,0x17,0xe0,0x29,0xf7,0x82,0x1c,0xf2,0x52};
static int overlap(const void *a,uint32_t an,const void *b,uint32_t bn) {
    uintptr_t x=(uintptr_t)a,y=(uintptr_t)b;
    return x>UINTPTR_MAX-an || y>UINTPTR_MAX-bn || (x<y+bn && y<x+an);
}
static int paths(const char *native,const char *module,char copy[80]) {
    char a[]="A:\\FENESTRA\\";
    a[0]=fx_port_active_drive();
    const char b[]="FENESTRA/";
    for(uint32_t i=0;i<sizeof(a)-1u;++i)if(native[i]!=a[i])return 0;
    for(uint32_t i=0;i<sizeof(b)-1u;++i)if(module[i]!=b[i])return 0;
    uint32_t i=0;
    for(;i<FX_MODULE_FILE_BYTES;++i) {
        char c=module[sizeof(b)-1u+i];
        if(native[sizeof(a)-1u+i]!=c)return 0;
        copy[sizeof(b)-1u+i]=c;if(!c)break;
    }
    if(i<5u || i>=FX_MODULE_FILE_BYTES)return 0;
    memcpy(copy,b,sizeof(b)-1u);return 1;
}
FxResult fx_z63_module_stage(FxZ63ModuleStage *s,const char *native_path,const char *module_path,
                          uint32_t bytes,const uint8_t *digest,uint64_t capabilities,
                          uint8_t *file_buffer,uint32_t file_capacity,
                          uint8_t *package,uint32_t package_capacity,
                          uint8_t *image,uint32_t image_capacity,uint64_t now) {
    if(!s || !native_path || !module_path || !bytes || bytes>FX_CARD_LIMIT ||
       !file_buffer || file_capacity<=bytes || file_capacity>FX_CARD_LIMIT+1u ||
       !package || package_capacity<bytes || package_capacity>FX_CARD_LIMIT ||
       !image || !image_capacity || image_capacity>FX_MODULE_MEMORY_LIMIT ||
       ((uintptr_t)image&4095u) || now>UINT64_MAX-10000u ||
       (file_buffer!=package && overlap(file_buffer,file_capacity,package,package_capacity)) ||
       overlap(file_buffer,file_capacity,image,image_capacity) ||
       overlap(package,package_capacity,image,image_capacity) ||
       overlap(s,(uint32_t)sizeof(*s),file_buffer,file_capacity) ||
       overlap(s,(uint32_t)sizeof(*s),package,package_capacity) ||
       overlap(s,(uint32_t)sizeof(*s),image,image_capacity))return FX_ARGUMENT;
    if(s->attempted)return FX_BUSY;
    /* Inputs may reside in discovery RAM beside this scope; snapshot them before
     * any native read or Loader initialization can change scratch storage. */
    char logical[80]={0},native[96]="A:\\FENESTRA\\";uint8_t pin[32]={0};
    native[0]=fx_port_active_drive();
    if(!paths(native_path,module_path,logical))return FX_ARGUMENT;
    memcpy(native+12u,logical+9u,FX_MODULE_FILE_BYTES);
    int pinned=digest!=NULL;
    if(pinned)memcpy(pin,digest,sizeof(pin));
    s->attempted=1u;FxTextFiles files;FxCardIO io;
    memcpy(s->module_path,logical,sizeof(logical));memcpy(s->digest,pin,sizeof(pin));
    FxResult r=fx_z63_card_files(&files,&s->native);
    if(r==FX_OK)r=fx_file_card_load_observed(&s->file,&files,native,s->module_path,file_buffer,file_capacity,bytes,s->file_observer);
    if(r==FX_OK) {
        fx_file_card_io(&s->file,&io);
        uint64_t budget=(uint64_t)package_capacity+image_capacity;
        fx_loader_init(&s->loader,capabilities,budget);
        r=pinned
            ? fx_loader_prepare(&s->loader,&io,s->module_path,bytes,s->digest,target,package,package_capacity,
                                image,image_capacity,now,10000u)
            : fx_loader_prepare_self_verified(&s->loader,&io,s->module_path,bytes,target,package,package_capacity,
                                              image,image_capacity,now,10000u);
        if(r==FX_OK && !pinned)memcpy(s->digest,s->loader.package_sha256,32u);
    }
    s->result=r;return r;
}
