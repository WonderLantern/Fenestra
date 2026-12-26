#include "fenestra_card_payload.h"
#include <assert.h>
#include <string.h>

enum { CAPACITY=32, FILE_CAPACITY=CAPACITY+FX_CARD_PAYLOAD_HEADER_MAX };
typedef struct {
    uint8_t file[FILE_CAPACITY+1],scratch[FILE_CAPACITY+1],image[CAPACITY];
    uint32_t bytes,position,closed,released,entered,image_bytes,entry,header_bytes,flags;
    uint32_t opens,time,ready_at;
    int missing,fail_mount,fail_close,removed;
} Fixture;

static FxCardMountState mounted(void *context) {
    Fixture *f=context;
    if(f->fail_mount || (f->removed && f->closed))return FX_CARD_MOUNT_FAILED;
    return f->time>=f->ready_at?FX_CARD_MOUNT_READY:FX_CARD_MOUNT_PENDING;
}

static uint64_t now(void *context) {
    return ((Fixture *)context)->time;
}

static FxResult wait_ms(void *context,uint32_t ms) {
    Fixture *f=context;
    assert(ms && ms<=25u);
    f->time+=ms;
    return FX_OK;
}

static void *allocate(void *context,uint32_t bytes) {
    Fixture *f=context;
    assert(bytes==sizeof(f->scratch));
    return f->scratch;
}

static void release(void *context,void *buffer) {
    Fixture *f=context;
    assert(f->closed==1u && buffer==f->scratch && !f->released);
    ++f->released;
}

static int32_t open_file(void *context,const char *path,uint32_t mode) {
    Fixture *f=context;
    assert(!strcmp(path,FX_CARD_PAYLOAD_PATH) && mode==FX_TEXT_READ);
    assert(f->time>=f->ready_at && !f->fail_mount && !f->opens);
    ++f->opens;
    return f->missing?(int32_t)UINT32_C(0x80000010):0;
}

static uint32_t read_file(void *context,int32_t fd,void *buffer,uint32_t maximum,uint32_t *actual) {
    Fixture *f=context;
    assert(fd==0 && !f->closed);
    *actual=f->bytes-f->position;
    if(*actual>maximum)*actual=maximum;
    memcpy(buffer,f->file+f->position,*actual);
    f->position+=*actual;
    return 0u;
}

static uint32_t close_file(void *context,int32_t fd) {
    Fixture *f=context;
    assert(fd==0 && !f->closed);
    ++f->closed;
    return f->fail_close?1u:0u;
}

static FxResult load_image(void *context,const void *file,uint32_t bytes) {
    Fixture *f=context;
    assert(f->closed==1u && !f->released);
    FxCardPayloadHeader header;
    FxResult result=fx_card_payload_parse(file,bytes,CAPACITY,&header);
    if(result==FX_OK) {
        memcpy(f->image,(const uint8_t *)file+header.header_bytes,header.image_bytes);
        f->image_bytes=header.image_bytes;
        f->entry=header.entry_offset;
        f->header_bytes=header.header_bytes;
        f->flags=header.flags;
        ++f->entered;
    }
    return result;
}

static FxResult read_payload(Fixture *f) {
    FxCardBootIO io={.context=f,.mount_state=mounted,.clock_ms=now,.wait_ms=wait_ms,
        .allocate=allocate,.release=release,.files={.context=f,.open=open_file,.read=read_file,.close=close_file},
        .missing_file_error=UINT32_C(0x80000010)};
    return fx_card_boot_read(&io,FX_CARD_PAYLOAD_PATH,FX_CARD_PAYLOAD_HEADER_BYTES+4u,FILE_CAPACITY,
                             100u,100u,load_image,f);
}

static Fixture example_ext(const uint32_t *image,uint32_t bytes,uint32_t entry,
                           uint32_t flags,const void *extra,uint32_t extra_bytes) {
    uint32_t hbytes=FX_CARD_PAYLOAD_HEADER_BYTES+extra_bytes;
    Fixture f={.bytes=hbytes+bytes};
    FxCardPayloadHeader header={FX_CARD_PAYLOAD_MAGIC,hbytes,bytes,entry,flags,0u};
    memcpy(f.file,&header,sizeof(header));
    if(extra_bytes)memcpy(f.file+sizeof(header),extra,extra_bytes);
    memcpy(f.file+hbytes,image,bytes);
    uint32_t crc=fx_card_payload_file_crc32(f.file,f.bytes);
    memcpy(f.file+20u,&crc,sizeof(crc));
    return f;
}

static Fixture example(const uint32_t *image,uint32_t bytes,uint32_t entry) {
    return example_ext(image,bytes,entry,0u,0,0u);
}

int main(void) {
    const uint32_t first[]={0xd65f03c0u};
    const uint32_t second[]={0xd503201fu,0xd65f03c0u};
    Fixture f=example(first,sizeof(first),0u);
    assert(read_payload(&f)==FX_OK && f.entered==1u && f.released==1u && f.entry==0u);
    assert(f.header_bytes==FX_CARD_PAYLOAD_HEADER_BYTES && f.flags==0u);
    assert(f.image_bytes==sizeof(first) && !memcmp(f.image,first,sizeof(first)));
    f=example(second,sizeof(second),4u);
    assert(read_payload(&f)==FX_OK && f.entered==1u && f.released==1u && f.entry==4u);
    assert(f.image_bytes==sizeof(second) && !memcmp(f.image,second,sizeof(second)));

    /* FNB3 forward-compatible extended header (32 B + advisory upper flag) parses and extracts exact image. */
    const uint8_t meta[8]={'M','E','T','A',1u,2u,3u,4u};
    f=example_ext(second,sizeof(second),4u,UINT32_C(0x00010000),meta,sizeof(meta));
    assert(read_payload(&f)==FX_OK && f.entered==1u && f.released==1u);
    assert(f.header_bytes==32u && f.flags==UINT32_C(0x00010000));
    assert(f.image_bytes==sizeof(second) && !memcmp(f.image,second,sizeof(second)));
    /* Flipping a byte inside extended header metadata must fail with FX_INTEGRITY. */
    f=example_ext(second,sizeof(second),4u,UINT32_C(0x00010000),meta,sizeof(meta));
    f.file[26u]^=0x80u;
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    /* PIE flag (bit 0) without FPI1 extension header fails closed with FX_INTEGRITY. */
    f=example_ext(second,sizeof(second),4u,FX_CARD_PAYLOAD_FLAG_PIE,0,0u);
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    /* Unknown mandatory flag (bit 1 in lower 16 bits) with valid CRC must fail closed with FX_CAPABILITY. */
    f=example_ext(second,sizeof(second),4u,UINT32_C(0x00000002),0,0u);
    assert(read_payload(&f)==FX_CAPABILITY && !f.entered && f.released);
    /* Corrupted mandatory flag (CRC mismatch) must report FX_INTEGRITY before capability check. */
    f=example_ext(second,sizeof(second),4u,0u,0,0u);
    f.file[16u]|=0x01u;
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    /* Unaligned or oversized header_bytes must fail with FX_INTEGRITY. */
    f=example(second,sizeof(second),4u);f.file[4u]=26u;
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    f=example(second,sizeof(second),4u);uint32_t big_hdr=FX_CARD_PAYLOAD_HEADER_MAX+4u;
    memcpy(f.file+4u,&big_hdr,sizeof(big_hdr));
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);

    /* Equal-length single-bit payload corruption must fail with FX_INTEGRITY (BOOT-08). */
    f=example(second,sizeof(second),4u);f.file[FX_CARD_PAYLOAD_HEADER_BYTES+2u]^=0x04u;
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    /* Corrupted CRC-32 header word at offset 20 must fail with FX_INTEGRITY. */
    f=example(second,sizeof(second),4u);f.file[20u]^=0x01u;
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    /* Aligned, in-range entry_offset corruption must fail with FX_INTEGRITY (R4-05). */
    f=example(second,sizeof(second),4u);f.file[12u]=0u;
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    /* Legacy FNB1 and pre-release draft FNB2 magics must both be rejected with FX_INTEGRITY. */
    f=example(second,sizeof(second),4u);f.file[3u]='1';
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    f=example(second,sizeof(second),4u);f.file[3u]='2';
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);

    f=example(second,sizeof(second),2u);
    assert(read_payload(&f)==FX_BOUNDS && !f.entered && f.released);
    f=example(second,sizeof(second),8u);
    assert(read_payload(&f)==FX_BOUNDS && !f.entered && f.released);
    f=example(second,sizeof(second),4u);f.file[0]=0u;
    assert(read_payload(&f)==FX_INTEGRITY && !f.entered && f.released);
    f=example(second,sizeof(second),4u);--f.bytes;
    assert(read_payload(&f)==FX_BOUNDS && !f.entered && f.released);
    f=example(second,sizeof(second),4u);f.bytes=sizeof(f.file);
    assert(read_payload(&f)==FX_BOUNDS && !f.entered && f.released);
    f=example(first,sizeof(first),0u);f.ready_at=50u;
    assert(read_payload(&f)==FX_OK && f.entered && f.time==50u);
    /* Final-tick mount READY (ready_at == timeout) succeeds via post-sleep re-poll (F-03). */
    f=example(first,sizeof(first),0u);f.ready_at=100u;
    assert(read_payload(&f)==FX_OK && f.entered && f.time==100u);
    f=example(first,sizeof(first),0u);f.ready_at=105u;
    assert(read_payload(&f)==FX_TIMEOUT && !f.opens && !f.entered);
    /* Null / non-24-byte header_crc32 guards (F-04). */
    assert(fx_card_payload_header_crc32(0,first)==0u);
    FxCardPayloadHeader bad_hdr={FX_CARD_PAYLOAD_MAGIC,32u,4u,0u,0u,0u};
    assert(fx_card_payload_header_crc32(&bad_hdr,first)==0u);
    f=example(first,sizeof(first),0u);f.fail_mount=1;
    assert(read_payload(&f)==FX_IO && !f.opens && !f.entered);
    f=example(first,sizeof(first),0u);f.missing=1;
    assert(read_payload(&f)==FX_EMPTY && f.opens && !f.closed && !f.entered);
    f=example(first,sizeof(first),0u);f.fail_close=1;
    assert(read_payload(&f)==FX_CLOSE && f.released && !f.entered);
    f=example(first,sizeof(first),0u);f.removed=1;
    assert(read_payload(&f)==FX_IO && f.released && !f.entered);
    return 0;
}
