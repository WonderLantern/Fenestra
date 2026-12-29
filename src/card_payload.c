#include "fenestra_card_payload.h"
#include "fenestra_memory.h"

enum { POLL_MS=5u, READ_CHUNK=524288u, HARD_LOAD_CAP_MS=60000u, INITIAL_BUF_CAP=512u*1024u };

#if defined(__aarch64__) && defined(__clang__) && \
    (!defined(__BYTE_ORDER__) || __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__)
#if __has_builtin(__builtin_arm_rsr64) && __has_builtin(__builtin_arm_crc32d) && __has_builtin(__builtin_arm_crc32b)
#define FX_AARCH64_HW_CRC32 1
typedef uint64_t FxCrcWord64 __attribute__((__may_alias__));

__attribute__((target("crc")))
static uint32_t crc32_hw_aarch64(uint32_t crc,const uint8_t *p,uint32_t bytes) {
    if(!((uintptr_t)p & 7u)) {
        const FxCrcWord64 *w=(const FxCrcWord64 *)(const void *)p;
        while(bytes>=8u) { crc=__builtin_arm_crc32d(crc,*w++); bytes-=8u; }
        p=(const uint8_t *)w;
    }
    while(bytes--)crc=__builtin_arm_crc32b(crc,*p++);
    return crc;
}
#endif
#endif

#if defined(FX_RAM_TINY)
static uint32_t crc32_sw(uint32_t crc,const uint8_t *p,uint32_t bytes) {
    for(uint32_t i=0u;i<bytes;++i) {
        crc^=p[i];
        for(uint32_t b=0u;b<8u;++b)
            crc=(crc>>1u)^(UINT32_C(0xedb88320)&(0u-(crc&1u)));
    }
    return crc;
}
#else
/* 16-entry nibble table (64 B .rodata): ~5x faster than bit-by-bit loop for
 * host/Core builds while keeping the 8 KiB card loader compact under FX_RAM_TINY. */
static const uint32_t crc32_nibble[16]={
    UINT32_C(0x00000000),UINT32_C(0x1db71064),UINT32_C(0x3b6e20c8),UINT32_C(0x26d930ac),
    UINT32_C(0x76dc4190),UINT32_C(0x6b6b51f4),UINT32_C(0x4db26158),UINT32_C(0x5005713c),
    UINT32_C(0xedb88320),UINT32_C(0xf00f9344),UINT32_C(0xd6d6a3e8),UINT32_C(0xcb61b38c),
    UINT32_C(0x9b64c2b0),UINT32_C(0x86d3d2d4),UINT32_C(0xa00ae278),UINT32_C(0xbdbdf21c)
};

static uint32_t crc32_sw(uint32_t crc,const uint8_t *p,uint32_t bytes) {
    for(uint32_t i=0u;i<bytes;++i) {
        crc^=p[i];
        crc=(crc>>4u)^crc32_nibble[crc&15u];
        crc=(crc>>4u)^crc32_nibble[crc&15u];
    }
    return crc;
}
#endif

static uint32_t crc32_step(uint32_t crc,const void *data,uint32_t bytes) {
    if(!bytes)return crc;
    const uint8_t *p=(const uint8_t *)data;
#ifdef FX_AARCH64_HW_CRC32
    if((__builtin_arm_rsr64("id_aa64isar0_el1") >> 16u) & 15u)
        return crc32_hw_aarch64(crc,p,bytes);
#endif
    return crc32_sw(crc,p,bytes);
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
    if((header.flags & (FX_CARD_PAYLOAD_FLAG_MANDATORY_MASK & ~FX_CARD_PAYLOAD_KNOWN_MANDATORY))!=0u)
        return FX_CAPABILITY;
    if((header.flags & FX_CARD_PAYLOAD_FLAG_PIE)!=0u) {
        FxCardPieHeader pie;
        FxResult pr=fx_card_pie_parse(file,bytes,&header,&pie);
        if(pr!=FX_OK)return pr;
    }
    *out=header;
    return FX_OK;
}

FxResult fx_card_pie_parse(const void *file,uint32_t bytes,const FxCardPayloadHeader *header,FxCardPieHeader *out) {
    if(!file || !header || !out || !(header->flags & FX_CARD_PAYLOAD_FLAG_PIE))return FX_ARGUMENT;
    if(header->header_bytes<FX_CARD_PAYLOAD_HEADER_BYTES+FX_CARD_PIE_HEADER_BYTES ||
       bytes<header->header_bytes || bytes-header->header_bytes!=header->image_bytes)
        return FX_INTEGRITY;
    FxCardPieHeader pie;
    memcpy(&pie,(const uint8_t *)file+FX_CARD_PAYLOAD_HEADER_BYTES,sizeof(pie));
    if(pie.magic!=FX_CARD_PIE_MAGIC)return FX_INTEGRITY;
    if(pie.rx_bytes<4096u || (pie.rx_bytes&4095u) || pie.rx_bytes>FX_CARD_PIE_MAX_BYTES ||
       (pie.rw_file_bytes&3u) || pie.rw_file_bytes>pie.rw_mem_bytes ||
       pie.rw_mem_bytes>FX_CARD_PIE_MAX_BYTES-pie.rx_bytes)
        return FX_BOUNDS;
    uint32_t file_data=pie.rx_bytes+pie.rw_file_bytes;
    if(header->entry_offset>=pie.rx_bytes || (header->entry_offset&3u) ||
       pie.reloc_offset!=file_data || pie.reloc_offset>header->image_bytes)
        return FX_BOUNDS;
    uint32_t rem=header->image_bytes-pie.reloc_offset;
    if((rem&3u) || pie.reloc_count!=rem/4u)return FX_BOUNDS;
    *out=pie;
    return FX_OK;
}

FxResult fx_card_pie_relocate(uint8_t *image_rw,uint32_t file_data_bytes,uint64_t runtime_base,
                              const void *relocs_le32,uint32_t reloc_count) {
    if(!image_rw || file_data_bytes<8u || (reloc_count && !relocs_le32))return FX_ARGUMENT;
    const uint8_t *r=(const uint8_t *)relocs_le32;
    uint32_t prev=0u;
    for(uint32_t i=0u;i<reloc_count;++i) {
        uint32_t off;
        memcpy(&off,r+(size_t)i*4u,4u);
        if((off&7u) || off>file_data_bytes-8u || (i && off<=prev))return FX_INTEGRITY;
        prev=off;
        uint64_t val;
        memcpy(&val,image_rw+off,8u);
        val+=runtime_base;
        memcpy(image_rw+off,&val,8u);
    }
    return FX_OK;
}

#if defined(__GNUC__) || defined(__clang__)
__attribute__((noinline))
#endif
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

#if defined(__GNUC__) || defined(__clang__)
__attribute__((noinline))
#endif
static int read_expired(uint64_t now,uint64_t began,uint64_t last_progress,uint32_t timeout,uint32_t hard_cap) {
    return (now>=last_progress && now-last_progress>=timeout) ||
           (now>=began && now-began>=hard_cap);
}

static FxResult read_body(const FxCardBootIO *io,uint32_t minimum,uint32_t maximum,int32_t fd,
                          uint64_t began,uint32_t timeout,uint8_t **buffer_io,uint32_t *cap_io,uint32_t *size) {
    uint32_t loaded=0u;
    uint64_t last_progress=began;
    const uint32_t hard_cap=timeout>HARD_LOAD_CAP_MS?timeout:HARD_LOAD_CAP_MS;
    for(uint32_t i=0;i<FX_READ_CALL_LIMIT;++i) {
        uint64_t now=io->clock_ms(io->context);
        if(read_expired(now,began,last_progress,timeout,hard_cap))return FX_TIMEOUT;
        if((i&7u)==0u && io->mount_state(io->context)!=FX_CARD_MOUNT_READY)return FX_IO;
        uint32_t requested=maximum+1u-loaded,actual=0u;
        if(requested>READ_CHUNK)requested=READ_CHUNK;
        if(loaded<*cap_io && requested>*cap_io-loaded)requested=*cap_io-loaded;
        if(loaded+requested>*cap_io) {
            uint32_t next_cap=*cap_io;
            uint32_t limit=maximum+1u;
            while(next_cap<loaded+requested) {
                next_cap=(next_cap>limit/2u)?limit:next_cap*2u;
            }
            uint8_t *grown=io->allocate(io->context,next_cap);
            if(!grown)return FX_BUDGET;
            if(loaded)memcpy(grown,*buffer_io,loaded);
            io->release(io->context,*buffer_io);
            *buffer_io=grown;
            *cap_io=next_cap;
        }
        if(io->files.read(io->files.context,fd,(*buffer_io)+loaded,requested,&actual))return FX_IO;
        now=io->clock_ms(io->context);
        if(read_expired(now,began,last_progress,timeout,hard_cap))return FX_TIMEOUT;
        if(actual>requested || actual>maximum-loaded)return FX_BOUNDS;
        if(!actual) {
            *size=loaded;
            return loaded>=minimum?FX_OK:FX_BOUNDS;
        }
        loaded+=actual;
        /* Progress lease (SL-10): renew idle timeout on forward bytes while
         * still enforcing hard_cap so slow large cards never false-timeout. */
        last_progress=now;
        if(io->progress)io->progress(io->context);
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
    const uint32_t hard_cap=load_timeout>HARD_LOAD_CAP_MS?load_timeout:HARD_LOAD_CAP_MS;
    const int32_t fd=io->files.open(io->files.context,path,FX_TEXT_READ);
    if(fd<0)return (uint32_t)fd==io->missing_file_error?FX_EMPTY:FX_IO;

    uint8_t *buffer=0;
    uint32_t loaded=0u;
    uint32_t buf_cap=(maximum+1u<=INITIAL_BUF_CAP)?(maximum+1u):INITIAL_BUF_CAP;
    if(elapsed(io,began)>=load_timeout)result=FX_TIMEOUT;
    else {
        buffer=io->allocate(io->context,buf_cap);
        result=buffer?read_body(io,minimum,maximum,fd,began,load_timeout,&buffer,&buf_cap,&loaded):FX_BUDGET;
    }
    if(io->files.close(io->files.context,fd) && result==FX_OK)result=FX_CLOSE;
    if(result==FX_OK) {
        if(elapsed(io,began)>=hard_cap)result=FX_TIMEOUT;
        else if(io->mount_state(io->context)!=FX_CARD_MOUNT_READY)result=FX_IO;
        else if(elapsed(io,began)>=hard_cap)result=FX_TIMEOUT;
        else result=accept(context,buffer,loaded);
    }
    if(buffer)io->release(io->context,buffer);
    return result;
}
