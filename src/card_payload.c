#include "fenestra_card_payload.h"
#include "fenestra_memory.h"

enum { POLL_MS=5u, READ_CHUNK=65536u };

/* 16-entry nibble table (64 B .rodata): ~5x faster than bit-by-bit loop while
 * staying tiny inside the 8 KiB card loader reservation. */
static const uint32_t crc32_nibble[16]={
    UINT32_C(0x00000000),UINT32_C(0x1db71064),UINT32_C(0x3b6e20c8),UINT32_C(0x26d930ac),
    UINT32_C(0x76dc4190),UINT32_C(0x6b6b51f4),UINT32_C(0x4db26158),UINT32_C(0x5005713c),
    UINT32_C(0xedb88320),UINT32_C(0xf00f9344),UINT32_C(0xd6d6a3e8),UINT32_C(0xcb61b38c),
    UINT32_C(0x9b64c2b0),UINT32_C(0x86d3d2d4),UINT32_C(0xa00ae278),UINT32_C(0xbdbdf21c)
};

static uint32_t crc32_step(uint32_t crc,const void *data,uint32_t bytes) {
    const uint8_t *p=(const uint8_t *)data;
    for(uint32_t i=0u;i<bytes;++i) {
        crc^=p[i];
        crc=(crc>>4u)^crc32_nibble[crc&15u];
        crc=(crc>>4u)^crc32_nibble[crc&15u];
    }
    return crc;
}

uint32_t fx_card_payload_crc32(const void *data,uint32_t bytes) {
    if(!data && bytes)return 0u;
    return ~crc32_step(UINT32_C(0xffffffff),data,bytes);
}

uint32_t fx_card_payload_file_crc32(const void *file,uint32_t file_bytes) {
    const uint8_t *p=(const uint8_t *)file;
    if(!p || file_bytes<FX_CARD_PAYLOAD_HEADER_BYTES)return 0u;
    uint32_t crc=crc32_step(UINT32_C(0xffffffff),p,20u);
    return ~crc32_step(crc,p+FX_CARD_PAYLOAD_HEADER_BYTES,file_bytes-FX_CARD_PAYLOAD_HEADER_BYTES);
}

uint32_t fx_card_payload_header_crc32(const FxCardPayloadHeader *header,const void *image) {
    if(!header || !image || header->header_bytes!=FX_CARD_PAYLOAD_HEADER_BYTES)return 0u;
    uint32_t crc=crc32_step(UINT32_C(0xffffffff),header,20u);
    return ~crc32_step(crc,image,header->image_bytes);
}

FxResult fx_card_payload_parse(const void *file,uint32_t bytes,uint32_t capacity,FxCardPayloadHeader *out) {
    if(!file || !out || bytes<sizeof(*out))return FX_ARGUMENT;
    FxCardPayloadHeader header;
    memcpy(&header,file,sizeof(header));
    if(header.magic!=FX_CARD_PAYLOAD_MAGIC ||
       header.header_bytes<sizeof(header) || header.header_bytes>FX_CARD_PAYLOAD_HEADER_MAX ||
       (header.header_bytes&3u))
        return FX_INTEGRITY;
    if(header.header_bytes>bytes || header.image_bytes!=bytes-header.header_bytes ||
       header.image_bytes<4u || header.image_bytes>capacity ||
       (header.entry_offset&3u) || header.entry_offset>header.image_bytes-4u)
        return FX_BOUNDS;
    if(fx_card_payload_file_crc32(file,bytes)!=header.crc32)
        return FX_INTEGRITY;
    if((header.flags&FX_CARD_PAYLOAD_FLAG_MANDATORY_MASK)!=0u)
        return FX_CAPABILITY;
    *out=header;
    return FX_OK;
}

static uint64_t elapsed(const FxCardBootIO *io,uint64_t began) {
    const uint64_t now=io->clock_ms(io->context);
    return now<began?0u:now-began;
}

static FxResult wait_for_mount(const FxCardBootIO *io,uint32_t timeout) {
    const uint64_t began=io->clock_ms(io->context);
    /* Also bound polling if the native clock stops advancing. */
    const uint32_t attempts=(timeout-1u)/POLL_MS+1u;
    for(uint32_t i=0;i<=attempts;++i) {
        const FxCardMountState state=io->mount_state(io->context);
        if(state==FX_CARD_MOUNT_READY)return FX_OK;
        if(state!=FX_CARD_MOUNT_PENDING)return FX_IO;
        const uint64_t spent=elapsed(io,began);
        if(spent>=timeout || i==attempts)return FX_TIMEOUT;
        const uint32_t remaining=timeout-(uint32_t)spent;
        const FxResult result=io->wait_ms(io->context,remaining<POLL_MS?remaining:POLL_MS);
        if(result!=FX_OK)return result;
    }
    return FX_TIMEOUT;
}

static FxResult read_body(const FxCardBootIO *io,uint32_t minimum,uint32_t maximum,int32_t fd,
                          uint64_t began,uint32_t timeout,uint8_t *buffer,uint32_t *size) {
    uint32_t loaded=0u;
    for(uint32_t i=0;i<FX_READ_CALL_LIMIT;++i) {
        if(elapsed(io,began)>=timeout)return FX_TIMEOUT;
        if(io->mount_state(io->context)!=FX_CARD_MOUNT_READY)return FX_IO;
        if(elapsed(io,began)>=timeout)return FX_TIMEOUT;
        uint32_t requested=maximum+1u-loaded,actual=0u;
        if(requested>READ_CHUNK)requested=READ_CHUNK;
        if(io->files.read(io->files.context,fd,buffer+loaded,requested,&actual))return FX_IO;
        if(actual>requested || actual>maximum-loaded)return FX_BOUNDS;
        if(!actual) {
            *size=loaded;
            return loaded>=minimum?FX_OK:FX_BOUNDS;
        }
        loaded+=actual;
    }
    return FX_IO;
}

FxResult fx_card_boot_read(const FxCardBootIO *io,const char *path,uint32_t minimum,uint32_t maximum,
    uint32_t mount_timeout,uint32_t load_timeout,
    FxResult (*accept)(void *,const void *,uint32_t),void *context) {
    if(!io || !path || !minimum || minimum>maximum || maximum>FX_CARD_READ_MAX ||
       !mount_timeout || !load_timeout || !io->mount_state || !io->clock_ms || !io->wait_ms ||
       !io->allocate || !io->release || !accept || !io->files.open || !io->files.read || !io->files.close)
        return FX_ARGUMENT;
    FxResult result=wait_for_mount(io,mount_timeout);
    if(result!=FX_OK)return result;

    const uint64_t began=io->clock_ms(io->context);
    const int32_t fd=io->files.open(io->files.context,path,FX_TEXT_READ);
    if(fd<0)return (uint32_t)fd==io->missing_file_error?FX_EMPTY:FX_IO;

    uint8_t *buffer=0;
    uint32_t loaded=0u;
    if(elapsed(io,began)>=load_timeout)result=FX_TIMEOUT;
    else {
        buffer=io->allocate(io->context,maximum+1u);
        result=buffer?read_body(io,minimum,maximum,fd,began,load_timeout,buffer,&loaded):FX_BUDGET;
    }
    if(io->files.close(io->files.context,fd) && result==FX_OK)result=FX_CLOSE;
    if(result==FX_OK) {
        if(elapsed(io,began)>=load_timeout)result=FX_TIMEOUT;
        else if(io->mount_state(io->context)!=FX_CARD_MOUNT_READY)result=FX_IO;
        else if(elapsed(io,began)>=load_timeout)result=FX_TIMEOUT;
        else result=accept(context,buffer,loaded);
    }
    if(buffer)io->release(io->context,buffer);
    return result;
}
