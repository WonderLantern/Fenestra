#include "fenestra_overlay_file.h"

FxResult fx_overlay_file_open(FxOverlay *store,FxOverlayActor actor,const char *binding,
                              uint64_t *handle,uint32_t *bytes) {
    if(handle)*handle=0u;
    if(bytes)*bytes=0u;
    if(!store || !binding || !*binding || !handle || !bytes)return FX_ARGUMENT;
    for(uint32_t i=0;i<store->target_count;++i) {
        const FxOverlayTargetSpec *spec=&store->targets[i].spec;
        uint32_t j=0;
        while(j<sizeof(spec->binding) && spec->binding[j] && binding[j]==spec->binding[j])
            ++j;
        if(j<sizeof(spec->binding) && !spec->binding[j] && !binding[j])
            return fx_overlay_open(store,actor,spec->id,0u,handle,bytes);
    }
    return FX_EMPTY;
}

static int overlay_path_reserved(const char *seg,uint32_t seg_len) {
    uint32_t stem=0u;
    while(stem<seg_len && seg[stem]!='.')++stem;
    while(stem && seg[stem-1u]==' ')--stem;
    char low[5];
    if(stem<3u || stem>4u)return 0;
    for(uint32_t i=0u;i<stem;++i) {
        char ch=seg[i];
        low[i]=(ch>='A' && ch<='Z')?(char)(ch+32):ch;
    }
    low[stem]=0;
    if(stem==3u)
        return (low[0]=='c' && low[1]=='o' && low[2]=='n') ||
               (low[0]=='p' && low[1]=='r' && low[2]=='n') ||
               (low[0]=='a' && low[1]=='u' && low[2]=='x') ||
               (low[0]=='n' && low[1]=='u' && low[2]=='l');
    return ((low[0]=='c' && low[1]=='o' && low[2]=='m') ||
            (low[0]=='l' && low[1]=='p' && low[2]=='t')) &&
           low[3]>='1' && low[3]<='9';
}

static FxResult card_path(const char *directory,const char *name,char *path,uint32_t capacity) {
    if(!directory || !name || !*name)return FX_ARGUMENT;
    uint32_t n=0u;
    while(n<capacity && directory[n]) {
        path[n]=directory[n];
        ++n;
    }
    if(!n || n==capacity || (path[n-1u]!='/' && path[n-1u]!='\\'))return FX_ARGUMENT;
    char sep=path[n-1u];
    uint32_t seg_start=0u,i=0u;
    while(name[i]) {
        if(i>=255u || n+1u>=capacity)return FX_BOUNDS;
        uint8_t c=(uint8_t)name[i];
        if(c<0x20u || c==0x7fu || c==':' || c=='*' || c=='?' || c=='"' ||
           c=='<' || c=='>' || c=='|')return FX_ARGUMENT;
        if(c=='/' || c=='\\') {
            uint32_t slen=i-seg_start;
            if(!slen)return FX_ARGUMENT;
            if((slen==1u && name[seg_start]=='.') ||
               (slen==2u && name[seg_start]=='.' && name[seg_start+1u]=='.') ||
               name[i-1u]=='.' || name[i-1u]==' ' ||
               overlay_path_reserved(name+seg_start,slen))
                return FX_ARGUMENT;
            path[n++]=sep;
            ++i;seg_start=i;
        } else if(c<0x80u) {
            path[n++]=(char)c;++i;
        } else {
            uint32_t cp=c,extra=0u,min_cp=0u;
            if(c>=0xc2u && c<0xe0u){cp&=31u;extra=1u;min_cp=128u;}
            else if(c>=0xe0u && c<0xf0u){cp&=15u;extra=2u;min_cp=2048u;}
            else if(c>=0xf0u && c<0xf5u){cp&=7u;extra=3u;min_cp=65536u;}
            else return FX_ARGUMENT;
            if(i+1u+extra>255u || n+1u+extra>=capacity)return FX_BOUNDS;
            path[n++]=(char)c;++i;
            for(uint32_t j=0u;j<extra;++j) {
                uint8_t b=(uint8_t)name[i++];
                if((b&0xc0u)!=0x80u)return FX_ARGUMENT;
                cp=(cp<<6)|(b&0x3fu);
                path[n++]=(char)b;
            }
            if(cp<min_cp || cp>0x10ffffu || (cp>=0xd800u && cp<=0xdfffu))return FX_ARGUMENT;
        }
    }
    uint32_t last_len=i-seg_start;
    if(!last_len || (last_len==1u && name[seg_start]=='.') ||
       (last_len==2u && name[seg_start]=='.' && name[seg_start+1u]=='.') ||
       name[i-1u]=='.' || name[i-1u]==' ' ||
       overlay_path_reserved(name+seg_start,last_len))return FX_ARGUMENT;
    path[n]=0;
    return FX_OK;
}

static FxResult card_read(void *context,void *data,uint32_t bytes,uint32_t *actual) {
    FxOverlayCardLoad *job=context;
    if(!job->open || job->close_attempted)return FX_STATE;
    return job->files.read(job->files.context,job->fd,data,bytes,actual)?FX_IO:FX_OK;
}

static FxResult card_close(void *context) {
    FxOverlayCardLoad *job=context;
    if(!job->open || job->close_attempted)return FX_STATE;
    job->close_attempted=1u;
    if(job->files.close(job->files.context,job->fd))return FX_CLOSE;
    job->open=0u;
    return FX_OK;
}

FxResult fx_overlay_card_begin(FxOverlayCardLoad *job,FxOverlay *store,FxOverlayActor actor,
    const FxOverlayCardSource *source,const char *name,const FxOverlayCardImage *image) {
    if(!job || !store || !actor.owner || !source || !image || !source->files.open ||
       !source->files.read || !source->files.close)return FX_ARGUMENT;
    if(job->open || job->bulk.store)return FX_BUSY;
    if(store->phase!=FX_OVERLAY_ACTIVE)return FX_STATE;
    if(actor.generation!=store->generation)return FX_STALE;

    char path[384];
    FxResult result=card_path(source->directory,name,path,sizeof(path));
    if(result!=FX_OK)return result;
    job->files=source->files;
    job->close_attempted=0u;
    job->fd=job->files.open(job->files.context,path,FX_TEXT_READ);
    if(job->fd<0)return (uint32_t)job->fd==source->missing_error?FX_EMPTY:FX_IO;
    job->open=1u;

    uint64_t stage=0u;
    result=fx_overlay_begin(store,actor,image->target,image->revision,image->bytes,
        image->original_sha256,image->replacement_sha256,&stage);
    if(result==FX_OK) {
        const FxOverlaySource reader={.context=job,.read=card_read,.close=card_close};
        result=fx_overlay_bulk_init(&job->bulk,store,actor,stage,reader);
        if(result==FX_OK)return FX_OK;
    }
    if(card_close(job)!=FX_OK)return fx_overlay_panic(store,FX_CLOSE);
    if(stage && store->phase==FX_OVERLAY_ACTIVE) {
        const FxResult cleanup=fx_overlay_abort(store,actor,stage);
        if(cleanup!=FX_OK)return cleanup;
    }
    return result;
}

FxResult fx_overlay_card_reset(FxOverlayCardLoad *job) {
    if(!job)return FX_ARGUMENT;
    if(job->open)return FX_BUSY;
    if(job->bulk.store) {
        FxOverlay *store=job->bulk.store;
        if(store->phase==FX_OVERLAY_FAULT)return FX_STATE;
        for(uint32_t i=0u;i<FX_OVERLAY_VERSIONS;++i) {
            const FxOverlayVersion *version=&store->versions[i];
            if(version->id==job->bulk.stage &&
               (version->state==FX_OVERLAY_WRITING || version->state==FX_OVERLAY_READY))
                return FX_BUSY;
        }
    }
    *job=(FxOverlayCardLoad){0};
    return FX_OK;
}
