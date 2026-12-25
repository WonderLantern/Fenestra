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
#include "overlay_recipe.h"

_Static_assert(sizeof(off_t) >= 8, "64-bit off_t required for FNR2 overlays");

#define TMPFS_MAGIC 0x01021994L
#define RAMFS_MAGIC 0x858458f6L
#ifndef UMOUNT_NOFOLLOW
#define UMOUNT_NOFOLLOW 0
#endif

typedef struct {
    int unmount;
    int ranges;
    const char *source_path;
    const char *target_path;
    const char *ram_dir;
    uint8_t identity[32];
    uint8_t expected[32];
    uint64_t limit;
} OverlayCli;

typedef struct {
    int source;
    int target;
    int root;
    int directory;
    int payload;
    int directory_mounted;
    int file_mounted;
    int target_mounted;
    int detached;
    int published;
    uint8_t *recipe;
    uint64_t recipe_bytes;
    FxOverlayRangeRegion64 range_region;
    struct stat original;
    struct stat source_stat;
    char root_path[64];
    char directory_path[128];
    char file_path[96];
    char target_proc[64];
    char name[48];
} OverlayState;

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

/* Preserve local static aliases for unit-test #include harnesses. */
static inline int write_fragment(int fd,uint64_t offset,const uint8_t *data,uint64_t bytes) {
    return fx_overlay_write_fragment_fd(fd,offset,data,bytes);
}

static inline FxResult read_snapshot(void *context,uint64_t offset,void *data,uint32_t bytes,uint32_t *actual) {
    return fx_overlay_read_snapshot_cb(context,offset,data,bytes,actual);
}

static inline int load_recipe_checked(int source,const struct stat *source_stat,const uint8_t digest[32],
                                      const uint8_t identity[32],uint64_t limit,
                                      uint8_t **recipe_out,uint64_t *recipe_bytes_out,
                                      FxOverlayRangeRegion64 *region_out) {
    return fx_overlay_load_recipe_checked(source,source_stat,digest,identity,limit,recipe_out,recipe_bytes_out,region_out);
}

static inline int compose_ranges_loaded(const uint8_t *recipe,uint64_t recipe_bytes,
                                        const FxOverlayRangeRegion64 *region,
                                        int target,int stage,const struct stat *target_stat,
                                        const uint8_t identity[32],uint64_t limit) {
    return fx_overlay_compose_ranges_loaded(recipe,recipe_bytes,region,target,stage,target_stat,identity,limit);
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

static int open_noatime_fallback(const char *path,int base_flags) {
    int fd=open(path,base_flags|O_NOATIME);
    if(fd<0 && errno==EPERM) {
        fd=open(path,base_flags);
        if(fd>=0)errno=0;
    }
    return fd;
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
    char *line=NULL;
    size_t cap=0u;
    int found=0,err=0;
    while(getline(&line,&cap,mi)>=0) {
        int matched=fx_overlay_mountinfo_line_matches(line,target_canon);
        if(matched<0){err=errno?errno:EIO;break;}
        if(matched){found=1;break;}
    }
    if(!err && ferror(mi))err=EIO;
    free(line);
    free(target_canon);
    if(fclose(mi) && !err)err=errno;
    if(err){errno=err;return -1;}
    return found;
}

static int detach_prior_overlays(const char *path,int *target_fd,struct stat *orig_stat,
                                 int *target_mounted,int *detached,const char **step) {
    for(int layer=0;*target_mounted>0;++layer) {
        if(layer>=64){errno=ELOOP;return -1;}
        *step="detach prior overlay";
        if(umount2(path,MNT_DETACH|UMOUNT_NOFOLLOW))return -1;
        *detached=1;
        *step="reopen underlying original";
        int under=open_noatime_fallback(path,O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
        struct stat under_stat;
        if(under<0 || regular(under,&under_stat)) {
            if(under>=0)close(under);
            return -1;
        }
        close(*target_fd);
        *target_fd=under;
        *orig_stat=under_stat;
        *step="inspect mountinfo";
        *target_mounted=is_file_mountpoint(path,orig_stat);
        if(*target_mounted<0)return -1;
    }
    return 0;
}

static int parse_cli(int argc,char **argv,OverlayCli *cfg) {
    const char *const program=argv[0];
    memset(cfg,0,sizeof(*cfg));
    cfg->limit=UINT64_C(67108864);
    if(argc==3 && !strcmp(argv[1],"--unmount")) {
        cfg->unmount=1;
        cfg->target_path=argv[2];
        return 0;
    }
    cfg->ranges=argc>1 && !strcmp(argv[1],"--ranges");
    if(cfg->ranges && (argc==7 || argc==8)) {
        if(fx_overlay_parse_digest(argv[2],cfg->identity)){errno=EINVAL;return fail("application SHA-256");}
        argv+=2;
        argc-=2;
    } else if(cfg->ranges || (argc!=5 && argc!=6)) {
        fprintf(stderr,"Usage: %s [--ranges APPLICATION_SHA256] SOURCE TARGET SHA256 RAM_DIRECTORY [MAX_BYTES]\n",program);
        return 2;
    }
    if(fx_overlay_parse_digest(argv[3],cfg->expected)){errno=EINVAL;return fail("replacement SHA-256");}
    if(argc==6 && fx_overlay_parse_max_bytes(argv[5],&cfg->limit))return fail("MAX_BYTES");
    if(argv[1][0]!='/' || argv[2][0]!='/' || argv[4][0]!='/') {
        errno=EINVAL;
        return fail("paths must be absolute");
    }
    cfg->source_path=argv[1];
    cfg->target_path=argv[2];
    cfg->ram_dir=argv[4];
    return 0;
}

static int run_unmount(const char *path) {
    if(path[0]!='/'){errno=EINVAL;return fail("paths must be absolute");}
    struct stat st;
    if(lstat(path,&st))return fail("stat target");
    if(!S_ISREG(st.st_mode)){errno=EINVAL;return fail("target must be a regular file");}
    if(umount2(path,MNT_DETACH|UMOUNT_NOFOLLOW))return fail("unmount target");
    fputs("Unmounted RAM replacement in the current mount namespace.\n",stdout);
    return 0;
}

static int prepare_staging(OverlayState *st,const OverlayCli *cfg,const char **step) {
    *step="open source";
    st->source=open_noatime_fallback(cfg->source_path,O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
    if(st->source<0 || regular(st->source,&st->source_stat))return -1;
    *step="open original";
    st->target=open_noatime_fallback(cfg->target_path,O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
    if(st->target<0 || regular(st->target,&st->original))return -1;
    *step="inspect mountinfo";
    st->target_mounted=is_file_mountpoint(cfg->target_path,&st->original);
    if(st->target_mounted<0)return -1;
    *step="open RAM directory";
    st->root=open(cfg->ram_dir,O_PATH|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if(st->root<0 || ram_storage(st->root))return -1;
    if(cfg->ranges) {
        /* Validate recipe digest & application identity BEFORE detaching any prior overlay (SL-31). */
        *step="verify range recipe";
        if(load_recipe_checked(st->source,&st->source_stat,cfg->expected,cfg->identity,cfg->limit,
                               &st->recipe,&st->recipe_bytes,&st->range_region))return -1;
    }
    *step="create private staging directory";
    if(proc_path(st->root_path,sizeof(st->root_path),st->root,""))return -1;
    int length=snprintf(st->directory_path,sizeof(st->directory_path),"%s/fenestra-overlay-XXXXXX",st->root_path);
    if(length<0 || (size_t)length>=sizeof(st->directory_path)){errno=ENAMETOOLONG;return -1;}
    if(!mkdtemp(st->directory_path)){st->directory_path[0]=0;return -1;}
    const char *basename=strrchr(st->directory_path,'/');
    if(!basename || strlen(basename+1u)>=sizeof(st->name)){errno=ENAMETOOLONG;return -1;}
    memcpy(st->name,basename+1u,strlen(basename+1u)+1u);
    /* A private staging mount permits moving the completed file mount even
     * when the caller's RAM directory has shared propagation. */
    *step="bind staging directory";
    if(mount(st->directory_path,st->directory_path,NULL,MS_BIND,NULL))return -1;
    st->directory_mounted=1;
    *step="make staging private";
    if(mount(NULL,st->directory_path,NULL,MS_PRIVATE,NULL))return -1;
    st->directory=open(st->directory_path,O_PATH|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if(st->directory<0 || ram_storage(st->directory))return -1;
    *step="create RAM snapshot";
    int access=cfg->ranges?O_RDWR:O_WRONLY;
    st->payload=openat(st->directory,"payload",access|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC,0600);
    return st->payload<0?-1:0;
}

static int build_and_publish(OverlayState *st,const OverlayCli *cfg,const char **step) {
    if(cfg->ranges && st->target_mounted) {
        /* Live replacement in --ranges mode: detach prior overlay(s) and reopen the true underlying file (SL-31). */
        if(detach_prior_overlays(cfg->target_path,&st->target,&st->original,&st->target_mounted,&st->detached,step))return -1;
    }
    *step="copy and verify replacement";
    if(cfg->ranges) {
        if(compose_ranges_loaded(st->recipe,st->recipe_bytes,&st->range_region,st->target,st->payload,&st->original,cfg->identity,cfg->limit))return -1;
    } else if(fx_overlay_copy_verified_fd(st->source,st->payload,cfg->expected,cfg->limit))return -1;
    if(st->target_mounted) {
        /* Detach prior overlay(s) before applying metadata so uid/gid/mode and
         * MS_NOEXEC always come from the true underlying file, not a prior overlay. */
        if(detach_prior_overlays(cfg->target_path,&st->target,&st->original,&st->target_mounted,&st->detached,step))return -1;
    }
    const struct stat original=st->original;
    *step="set snapshot ownership";
    /* Preserve true underlying file permissions (incl. execute bit) across hot-replace (SL-31). */
    mode_t mode=original.st_mode&0777u;
    if(fchown(st->payload,original.st_uid,original.st_gid) || fchmod(st->payload,mode))return -1;
    *step="close snapshot";
    if(close(st->payload)){st->payload=-1;return -1;}
    st->payload=-1;
    if(proc_path(st->file_path,sizeof(st->file_path),st->directory,"/payload") ||
       proc_path(st->target_proc,sizeof(st->target_proc),st->target,""))return -1;
    *step="bind RAM snapshot";
    if(mount(st->file_path,st->file_path,NULL,MS_BIND,NULL))return -1;
    st->file_mounted=1;
    *step="make snapshot read-only";
    unsigned long flags=MS_BIND|MS_REMOUNT|MS_RDONLY|MS_NODEV|MS_NOSUID;
    if((original.st_mode&0111u)==0u)flags|=MS_NOEXEC;
    if(mount(NULL,st->file_path,NULL,flags,NULL))return -1;
    *step="publish RAM snapshot";
    if(mount(st->file_path,st->target_proc,NULL,MS_MOVE,NULL))return -1;
    st->file_mounted=0;
    st->published=1;
    return 0;
}

static int finalize_overlay(OverlayState *st,const char *step,int result) {
    if(result) {
        int saved=errno;
        (void)fail(step);
        if(st->detached && !st->published) {
            fputs("fenestra_file_overlay: previous overlay was detached before failure; target reverted to underlying file\n",stderr);
            result=2;
        }
        errno=saved;
    }
    free(st->recipe);
    int cleanup_failed=0;
    if(st->payload>=0)close(st->payload);
    if(st->file_mounted && umount2(st->file_path,MNT_DETACH)){(void)fail("remove staging file mount");cleanup_failed=1;}
    if(st->directory>=0) {
        if(unlinkat(st->directory,"payload",0) && errno!=ENOENT){(void)fail("remove staging file");cleanup_failed=1;}
        close(st->directory);
    }
    if(st->directory_mounted && umount2(st->directory_path,MNT_DETACH)){(void)fail("remove staging directory mount");cleanup_failed=1;}
    if(st->root>=0 && st->name[0] && unlinkat(st->root,st->name,AT_REMOVEDIR)){(void)fail("remove staging directory");cleanup_failed=1;}
    if(st->root>=0)close(st->root);
    if(st->source>=0)close(st->source);
    if(st->target>=0)close(st->target);
    if(st->published) {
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

int main(int argc,char **argv) {
    OverlayCli cfg;
    int cli_rc=parse_cli(argc,argv,&cfg);
    if(cli_rc)return cli_rc;
    if(cfg.unmount)return run_unmount(cfg.target_path);
    OverlayState st={.source=-1,.target=-1,.root=-1,.directory=-1,.payload=-1};
    const char *step="open source";
    int result=1;
    if(!prepare_staging(&st,&cfg,&step) && !build_and_publish(&st,&cfg,&step))result=0;
    return finalize_overlay(&st,step,result);
}
