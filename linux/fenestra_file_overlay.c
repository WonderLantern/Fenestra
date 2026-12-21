/* Publish one verified RAM file over an existing path in this mount
 * namespace. All output files are created on a verified RAM filesystem.
 * Privileges come from the caller. The kernel enforces mount permissions.
 *
 * Exit codes (LINUX-01):
 *   0: replacement published and staging cleaned cleanly.
 *   1: failed before detaching or modifying target (prior state untouched).
 *   2: failed after detaching a prior overlay; target reverted to underlying file.
 *   3: replacement is active, but post-publish staging cleanup failed. */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <unistd.h>
#include "fenestra_overlay_ranges.h"

_Static_assert(sizeof(off_t) >= 8, "64-bit off_t required for FNR2 overlays");

#define TMPFS_MAGIC 0x01021994L
#define RAMFS_MAGIC 0x858458f6L

static int fail(const char *step) {
    fprintf(stderr,"fenestra-file-overlay: %s: %s\n",step,strerror(errno));
    return 1;
}

static int proc_path(char *out,size_t capacity,int fd,const char *suffix) {
    int length=snprintf(out,capacity,"/proc/self/fd/%d%s",fd,suffix);
    if(length<0 || (size_t)length>=capacity){errno=ENAMETOOLONG;return -1;}
    return 0;
}

static int regular(int fd,struct stat *out) {
    if(fstat(fd,out))return -1;
    if(!S_ISREG(out->st_mode)){errno=EINVAL;return -1;}
    return 0;
}

static int parse_digest(const char *text,uint8_t out[32]) {
    if(strlen(text)!=64u)return -1;
    for(size_t i=0;i<32u;++i) {
        unsigned value=0u;
        for(size_t j=0;j<2u;++j) {
            unsigned char c=(unsigned char)text[2u*i+j];
            unsigned digit;
            if(c>='0' && c<='9')digit=(unsigned)(c-'0');
            else if(c>='a' && c<='f')digit=(unsigned)(c-'a')+10u;
            else if(c>='A' && c<='F')digit=(unsigned)(c-'A')+10u;
            else return -1;
            value=value*16u+digit;
        }
        out[i]=(uint8_t)value;
    }
    return 0;
}

static int ram_storage(int fd) {
    struct statfs fs;
    if(fstatfs(fd,&fs))return -1;
    if((unsigned long)fs.f_type==RAMFS_MAGIC)return 0;
    if((unsigned long)fs.f_type!=TMPFS_MAGIC){errno=EROFS;return -1;}
    /* Linux 4.14 lacks the later tmpfs noswap mount option.
     * Treat missing /proc/swaps (CONFIG_SWAP=n) as zero active swap devices. */
    FILE *swaps=fopen("/proc/swaps","re");
    if(!swaps)return errno==ENOENT?0:-1;
    char line[4096];
    int error=0;
    if(!fgets(line,sizeof(line),swaps))error=EIO;
    else if(fgets(line,sizeof(line),swaps))error=EBUSY;
    if(ferror(swaps))error=EIO;
    if(fclose(swaps) && !error)error=errno;
    if(error){errno=error;return -1;}
    return 0;
}

static int copy_verified(int source,int destination,const uint8_t expected[32],uint64_t limit) {
    uint8_t data[65536],actual[32];
    uint64_t copied=0u;
    FxSha256 hash;
    fx_sha256_init(&hash);
    for(;;) {
        ssize_t bytes=read(source,data,sizeof(data));
        if(bytes<0){if(errno==EINTR)continue;return -1;}
        if(!bytes)break;
        if((uint64_t)bytes>limit-copied){errno=EFBIG;return -1;}
        copied+=(uint64_t)bytes;
        if(expected && fx_sha256_update(&hash,data,(size_t)bytes)!=FX_OK){errno=EOVERFLOW;return -1;}
        size_t offset=0u;
        while(offset<(size_t)bytes) {
            ssize_t done=write(destination,data+offset,(size_t)bytes-offset);
            if(done<0){if(errno==EINTR)continue;return -1;}
            if(!done){errno=EIO;return -1;}
            offset+=(size_t)done;
        }
    }
    if(expected) {
        fx_sha256_final(&hash,actual);
        if(memcmp(actual,expected,32u)){errno=EBADMSG;return -1;}
    }
    return 0;
}

static ssize_t read_retry(int fd,void *data,size_t bytes) {
    ssize_t result;
    do {result=read(fd,data,bytes);} while(result<0 && errno==EINTR);
    return result;
}

static int read_recipe(int fd,uint8_t *data,size_t bytes,const uint8_t expected[32]) {
    size_t loaded=0u;
    FxSha256 hash;
    fx_sha256_init(&hash);
    while(loaded<bytes) {
        size_t chunk=bytes-loaded;
        if(chunk>65536u)chunk=65536u;
        ssize_t count=read_retry(fd,data+loaded,chunk);
        if(count<0)return -1;
        if(!count){errno=EBADMSG;return -1;}
        if(fx_sha256_update(&hash,data+loaded,(size_t)count)!=FX_OK){errno=EOVERFLOW;return -1;}
        loaded+=(size_t)count;
    }
    uint8_t extra,actual[32];
    ssize_t trailing=read_retry(fd,&extra,1u);
    if(trailing<0)return -1;
    if(trailing){errno=EBADMSG;return -1;}
    fx_sha256_final(&hash,actual);
    if(memcmp(expected,actual,sizeof(actual))) {
        errno=EBADMSG;
        return -1;
    }
    return 0;
}

static int write_fragment(int fd,uint64_t offset,const uint8_t *data,uint64_t bytes) {
    if(offset>(uint64_t)INT64_MAX || bytes>(uint64_t)INT64_MAX-offset) {
        errno=EOVERFLOW;
        return -1;
    }
    uint64_t written=0u;
    while(written<bytes) {
        size_t chunk=bytes-written>65536u?65536u:(size_t)(bytes-written);
        ssize_t count=pwrite(fd,data+written,chunk,(off_t)(offset+written));
        if(count<0){if(errno==EINTR)continue;return -1;}
        if(!count){errno=EIO;return -1;}
        written+=(uint64_t)count;
    }
    return 0;
}

static FxResult read_snapshot(void *context,uint64_t offset,void *data,uint32_t bytes,uint32_t *actual) {
    *actual=0u;
    if(offset>INT64_MAX)return FX_BOUNDS;
    int fd=*(const int *)context;
    ssize_t count;
    do {count=pread(fd,data,bytes,(off_t)offset);} while(count<0 && errno==EINTR);
    if(count<0)return FX_IO;
    *actual=(uint32_t)count;
    return FX_OK;
}

static int load_recipe_checked(int source,const struct stat *source_stat,const uint8_t digest[32],
                               const uint8_t identity[32],uint64_t limit,
                               uint8_t **recipe_out,uint64_t *recipe_bytes_out,
                               FxOverlayRangeRegion64 *region_out) {
    if(source_stat->st_size<(off_t)FX_RANGE_HEADER_BYTES ||
       (uint64_t)source_stat->st_size>SIZE_MAX ||
       (uint64_t)source_stat->st_size>limit) {
        errno=EFBIG;
        return -1;
    }
    uint64_t recipe_bytes=(uint64_t)source_stat->st_size;
    uint8_t *recipe=malloc((size_t)recipe_bytes);
    if(!recipe)return -1;
    if(read_recipe(source,recipe,(size_t)recipe_bytes,digest)) {
        int saved=errno;free(recipe);errno=saved;return -1;
    }
    FxOverlayRangeRegion64 region;
    FxResult selection=fx_overlay_ranges_region64(recipe,recipe_bytes,identity,&region);
    if(selection!=FX_OK) {
        free(recipe);
        errno=selection==FX_EMPTY?ENOENT:EBADMSG;
        return -1;
    }
    *recipe_out=recipe;*recipe_bytes_out=recipe_bytes;*region_out=region;
    return 0;
}

static int compose_ranges_loaded(const uint8_t *recipe,uint64_t recipe_bytes,
                                 const FxOverlayRangeRegion64 *region,
                                 int target,int stage,const struct stat *target_stat,
                                 const uint8_t identity[32],uint64_t limit) {
    if(target_stat->st_size<=0 || (uint64_t)target_stat->st_size>limit) {
        errno=EFBIG;
        return -1;
    }
    uint64_t snapshot_bytes=(uint64_t)target_stat->st_size;
    if(region->offset>snapshot_bytes || region->bytes>snapshot_bytes-region->offset) {
        errno=EBADMSG;
        return -1;
    }
    if(copy_verified(target,stage,NULL,limit))return -1;
    struct stat after,copied;
    if(fstat(target,&after) || fstat(stage,&copied))return -1;
    if(copied.st_size!=target_stat->st_size || after.st_size!=target_stat->st_size ||
       after.st_mtim.tv_sec!=target_stat->st_mtim.tv_sec ||
       after.st_mtim.tv_nsec!=target_stat->st_mtim.tv_nsec ||
       after.st_ctim.tv_sec!=target_stat->st_ctim.tv_sec ||
       after.st_ctim.tv_nsec!=target_stat->st_ctim.tv_nsec) {
        errno=ESTALE;
        return -1;
    }
    FxOverlayRangeOriginal64 original={.bytes=region->bytes,.offset=region->offset};
    memcpy(original.application_sha256,identity,sizeof(original.application_sha256));
    FxOverlayRangeIO io={.context=&stage,.read=read_snapshot};
    FxOverlayRangeView view;
    FxResult verified=fx_overlay_ranges_init_io64(&view,recipe,recipe_bytes,&original,&io);
    if(verified==FX_OK) {
        uint8_t scratch[4096];
        do {verified=fx_overlay_ranges_verify_io(&view,scratch,sizeof(scratch));} while(verified==FX_BUSY);
    }
    if(verified!=FX_OK){errno=EBADMSG;return -1;}
    for(uint32_t i=0;i<view.segment_count;++i) {
        uint64_t offset=0u;
        uint64_t bytes=0u;
        const uint8_t *fragment=NULL;
        if(fx_overlay_ranges_fragment64(&view,i,&offset,&fragment,&bytes)!=FX_OK) {
            errno=EBADMSG;
            return -1;
        }
        if(offset>UINT64_MAX-region->offset){errno=EOVERFLOW;return -1;}
        if(write_fragment(stage,region->offset+offset,fragment,bytes))return -1;
    }
    return 0;
}

static int open_noatime_fallback(const char *path,int base_flags) {
    int fd=open(path,base_flags|O_NOATIME);
    if(fd<0 && errno==EPERM) {
        fd=open(path,base_flags);
        if(fd>=0)errno=0;
    }
    return fd;
}

static int unescape_mountinfo(const char *src,size_t len,char *dst,size_t cap) {
    size_t out=0u;
    for(size_t i=0u;i<len;++i) {
        char ch=src[i];
        if(ch=='\\') {
            if(i+3u>=len){errno=EILSEQ;return -1;}
            unsigned a=(unsigned)(src[i+1u]-'0');
            unsigned b=(unsigned)(src[i+2u]-'0');
            unsigned c=(unsigned)(src[i+3u]-'0');
            if(a>3u || b>7u || c>7u){errno=EILSEQ;return -1;}
            ch=(char)((a<<6)|(b<<3)|c);
            if(ch=='\0'){errno=EILSEQ;return -1;}
            i+=3u;
        }
        if(out+1u>=cap){errno=ENAMETOOLONG;return -1;}
        dst[out++]=ch;
    }
    dst[out]='\0';
    return 0;
}

static int is_file_mountpoint(const char *path,const struct stat *st) {
    /* Resolve path via realpath() instead of readlink("/proc/self/fd/N"):
     * after publishing and unlinking staging payload, st_nlink==0 and kernel
     * d_path() appends " (deleted)" which breaks exact mountinfo comparison. */
    char *target_canon=realpath(path,NULL);
    if(!target_canon)return -1;
    struct stat lst;
    if(lstat(target_canon,&lst)) {
        int saved=errno;free(target_canon);errno=saved;return -1;
    }
    if(lst.st_dev!=st->st_dev || lst.st_ino!=st->st_ino) {
        free(target_canon);errno=ESTALE;return -1;
    }
    FILE *mi=fopen("/proc/self/mountinfo","re");
    if(!mi){int saved=errno;free(target_canon);errno=saved;return -1;}
    char *line=NULL,*mp=NULL;
    size_t cap=0u,mp_cap=0u;
    ssize_t n;
    int found=0,err=0;
    while((n=getline(&line,&cap,mi))>=0) {
        const char *p=line;
        /* Skip fields 1..4 (mount_id, parent_id, dev, root) to reach field 5 (mount_point). */
        for(int f=0;f<4;++f) {
            const char *sp=strchr(p,' ');
            if(!sp){err=EIO;break;}
            p=sp+1;
        }
        if(err)break;
        const char *end=strchr(p,' ');
        if(!end){err=EIO;break;}
        size_t flen=(size_t)(end-p);
        if(flen+1u>mp_cap) {
            char *next=realloc(mp,flen+1u);
            if(!next){err=errno?errno:ENOMEM;break;}
            mp=next;mp_cap=flen+1u;
        }
        if(unescape_mountinfo(p,flen,mp,mp_cap)){err=errno?errno:EIO;break;}
        if(!strcmp(mp,target_canon)){found=1;break;}
    }
    if(!err && ferror(mi))err=EIO;
    free(mp);
    free(line);
    free(target_canon);
    if(fclose(mi) && !err)err=errno;
    if(err){errno=err;return -1;}
    return found;
}

int main(int argc,char **argv) {
    const char *const program=argv[0];
    if(argc==3 && !strcmp(argv[1],"--unmount")) {
        if(argv[2][0]!='/'){errno=EINVAL;return fail("paths must be absolute");}
        struct stat st;
        if(lstat(argv[2],&st))return fail("stat target");
        if(!S_ISREG(st.st_mode)){errno=EINVAL;return fail("target must be a regular file");}
        if(umount2(argv[2],MNT_DETACH))return fail("unmount target");
        fputs("Unmounted RAM replacement in the current mount namespace.\n",stdout);
        return 0;
    }
    int ranges=argc>1 && !strcmp(argv[1],"--ranges");
    uint8_t identity[32];
    if(ranges && (argc==7 || argc==8)) {
        if(parse_digest(argv[2],identity)){errno=EINVAL;return fail("application SHA-256");}
        argv+=2;
        argc-=2;
    } else if(ranges || (argc!=5 && argc!=6)) {
        fprintf(stderr,"Usage: %s [--ranges APPLICATION_SHA256] SOURCE TARGET SHA256 RAM_DIRECTORY [MAX_BYTES]\n",program);
        return 2;
    }
    uint8_t expected[32];
    uint64_t limit=UINT64_C(67108864);
    if(parse_digest(argv[3],expected)){errno=EINVAL;return fail("replacement SHA-256");}
    if(argc==6) {
        char *end;
        errno=0;
        unsigned long long value=strtoull(argv[5],&end,10);
        if(errno || !*argv[5] || argv[5][0]=='-' || *end || !value) {
            errno=EINVAL;
            return fail("MAX_BYTES");
        }
        limit=(uint64_t)value;
    }
    if(argv[1][0]!='/' || argv[2][0]!='/' || argv[4][0]!='/') {
        errno=EINVAL;
        return fail("paths must be absolute");
    }
    int source=-1,target=-1,root=-1,directory=-1,payload=-1;
    int directory_mounted=0,file_mounted=0,detached=0,published=0,result=1;
    uint8_t *recipe=NULL;
    uint64_t recipe_bytes=0u;
    FxOverlayRangeRegion64 range_region={0};
    const char *step="open source";
    char root_path[64],directory_path[128]="",file_path[96]="",target_path[64],name[48]="";
    struct stat original,source_stat;
    source=open_noatime_fallback(argv[1],O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
    if(source<0 || regular(source,&source_stat))goto cleanup;
    step="open original";
    target=open_noatime_fallback(argv[2],O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
    if(target<0 || regular(target,&original))goto cleanup;
    step="inspect mountinfo";
    int target_mounted=is_file_mountpoint(argv[2],&original);
    if(target_mounted<0)goto cleanup;
    step="open RAM directory";
    root=open(argv[4],O_PATH|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if(root<0 || ram_storage(root))goto cleanup;
    if(ranges) {
        /* Validate recipe digest & application identity BEFORE detaching any prior overlay (SL-31). */
        step="verify range recipe";
        if(load_recipe_checked(source,&source_stat,expected,identity,limit,&recipe,&recipe_bytes,&range_region))goto cleanup;
    }
    step="create private staging directory";
    if(proc_path(root_path,sizeof(root_path),root,""))goto cleanup;
    int length=snprintf(directory_path,sizeof(directory_path),"%s/fenestra-overlay-XXXXXX",root_path);
    if(length<0 || (size_t)length>=sizeof(directory_path)){errno=ENAMETOOLONG;goto cleanup;}
    if(!mkdtemp(directory_path)){directory_path[0]=0;goto cleanup;}
    const char *basename=strrchr(directory_path,'/');
    if(!basename || strlen(basename+1u)>=sizeof(name)){errno=ENAMETOOLONG;goto cleanup;}
    memcpy(name,basename+1u,strlen(basename+1u)+1u);
    /* A private staging mount permits moving the completed file mount even
     * when the caller's RAM directory has shared propagation. */
    step="bind staging directory";
    if(mount(directory_path,directory_path,NULL,MS_BIND,NULL))goto cleanup;
    directory_mounted=1;
    step="make staging private";
    if(mount(NULL,directory_path,NULL,MS_PRIVATE,NULL))goto cleanup;
    directory=open(directory_path,O_PATH|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if(directory<0 || ram_storage(directory))goto cleanup;
    step="create RAM snapshot";
    int access=ranges?O_RDWR:O_WRONLY;
    payload=openat(directory,"payload",access|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC,0600);
    if(payload<0)goto cleanup;
    if(ranges && target_mounted) {
        /* Live replacement in --ranges mode: detach prior overlay(s) and reopen the true underlying file (SL-31). */
        for(int layer=0;target_mounted>0;++layer) {
            if(layer>=64){errno=ELOOP;goto cleanup;}
            step="detach prior overlay";
            if(umount2(argv[2],MNT_DETACH))goto cleanup;
            detached=1;
            step="reopen underlying original";
            int under=open_noatime_fallback(argv[2],O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
            struct stat under_stat;
            if(under<0 || regular(under,&under_stat)) {
                if(under>=0)close(under);
                goto cleanup;
            }
            close(target);
            target=under;
            original=under_stat;
            step="inspect mountinfo";
            target_mounted=is_file_mountpoint(argv[2],&original);
            if(target_mounted<0)goto cleanup;
        }
    }
    step="copy and verify replacement";
    if(ranges) {
        if(compose_ranges_loaded(recipe,recipe_bytes,&range_region,target,payload,&original,identity,limit))goto cleanup;
    } else if(copy_verified(source,payload,expected,limit))goto cleanup;
    if(target_mounted) {
        /* Detach prior overlay(s) before applying metadata so uid/gid/mode and
         * MS_NOEXEC always come from the true underlying file, not a prior overlay. */
        for(int layer=0;target_mounted>0;++layer) {
            if(layer>=64){errno=ELOOP;goto cleanup;}
            step="detach prior overlay";
            if(umount2(argv[2],MNT_DETACH))goto cleanup;
            detached=1;
            step="reopen underlying original";
            int under=open_noatime_fallback(argv[2],O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
            struct stat under_stat;
            if(under<0 || regular(under,&under_stat)) {
                if(under>=0)close(under);
                goto cleanup;
            }
            close(target);
            target=under;
            original=under_stat;
            step="inspect mountinfo";
            target_mounted=is_file_mountpoint(argv[2],&original);
            if(target_mounted<0)goto cleanup;
        }
    }
    step="set snapshot ownership";
    /* Preserve true underlying file permissions (incl. execute bit) across hot-replace (SL-31). */
    mode_t mode=original.st_mode&0777u;
    if(fchown(payload,original.st_uid,original.st_gid) || fchmod(payload,mode))goto cleanup;
    step="close snapshot";
    if(close(payload)){payload=-1;goto cleanup;}
    payload=-1;
    if(proc_path(file_path,sizeof(file_path),directory,"/payload") ||
       proc_path(target_path,sizeof(target_path),target,""))goto cleanup;
    step="bind RAM snapshot";
    if(mount(file_path,file_path,NULL,MS_BIND,NULL))goto cleanup;
    file_mounted=1;
    step="make snapshot read-only";
    unsigned long flags=MS_BIND|MS_REMOUNT|MS_RDONLY|MS_NODEV|MS_NOSUID;
    if((original.st_mode&0111u)==0u)flags|=MS_NOEXEC;
    if(mount(NULL,file_path,NULL,flags,NULL))goto cleanup;
    step="publish RAM snapshot";
    if(mount(file_path,target_path,NULL,MS_MOVE,NULL))goto cleanup;
    file_mounted=0;
    published=1;
    result=0;
cleanup:
    if(result) {
        int saved=errno;
        (void)fail(step);
        if(detached && !published) {
            fputs("fenestra_file_overlay: previous overlay was detached before failure; target reverted to underlying file\n",stderr);
            result=2;
        }
        errno=saved;
    }
    free(recipe);
    int cleanup_failed=0;
    if(payload>=0)close(payload);
    if(file_mounted && umount2(file_path,MNT_DETACH)) {
        (void)fail("remove staging file mount");
        cleanup_failed=1;
    }
    if(directory>=0) {
        if(unlinkat(directory,"payload",0) && errno!=ENOENT) {
            (void)fail("remove staging file");
            cleanup_failed=1;
        }
        close(directory);
    }
    if(directory_mounted && umount2(directory_path,MNT_DETACH)) {
        (void)fail("remove staging directory mount");
        cleanup_failed=1;
    }
    if(root>=0 && name[0] && unlinkat(root,name,AT_REMOVEDIR)) {
        (void)fail("remove staging directory");
        cleanup_failed=1;
    }
    if(root>=0)close(root);
    if(source>=0)close(source);
    if(target>=0)close(target);
    if(published) {
        fputs("Published read-only RAM replacement in the current mount namespace.\n",stdout);
        if(cleanup_failed) {
            fputs("fenestra_file_overlay: replacement is active, but staging cleanup failed\n",stderr);
            result=3;
        }
    } else if(cleanup_failed && !result) {
        result=1;
    }
    return result;
}
