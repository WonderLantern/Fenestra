#include "internal/native_resources_internal.h"
#include "fenestra_port_card_shim.h"

/* Normal original card functions only. Allows subdirectories under <boot>:\FENESTRA\
 * as well as explicit <boot>:/, A:/, or B:/ card paths up to 255 bytes (ASCII and
 * Latin-1 U+0080..U+00FF transcoded to 1 byte for narrow PrFILE2; >U+00FF rejected)
 * while blocking ".." traversal, control characters, wildcards, and non-card volumes. */
static int card_path_reserved(const char *seg, uint32_t seg_len) {
    uint32_t stem = 0u;
    while (stem < seg_len && seg[stem] != '.') ++stem;
    while (stem && seg[stem - 1u] == ' ') --stem;
    char low[5];
    if (stem < 3u || stem > 4u) return 0;
    for (uint32_t i = 0u; i < stem; ++i) {
        char ch = seg[i];
        low[i] = (ch >= 'A' && ch <= 'Z') ? (char)(ch + 32) : ch;
    }
    low[stem] = '\0';
    if (stem == 3u)
        return (low[0] == 'c' && low[1] == 'o' && low[2] == 'n') ||
               (low[0] == 'p' && low[1] == 'r' && low[2] == 'n') ||
               (low[0] == 'a' && low[1] == 'u' && low[2] == 'x') ||
               (low[0] == 'n' && low[1] == 'u' && low[2] == 'l');
    return ((low[0] == 'c' && low[1] == 'o' && low[2] == 'm') ||
            (low[0] == 'l' && low[1] == 'p' && low[2] == 't')) &&
           low[3] >= '1' && low[3] <= '9';
}

static int card_path_seg_ok(const char *seg, uint32_t slen) {
    if (!slen) return 0;
    if ((slen == 1u && seg[0] == '.') ||
        (slen == 2u && seg[0] == '.' && seg[1] == '.') ||
        seg[slen - 1u] == '.' || seg[slen - 1u] == ' ' ||
        card_path_reserved(seg, slen))
        return 0;
    return 1;
}

static int card_path_forbidden_char(unsigned char c) {
    return c < 0x20u || c == 0x7fu || c == ':' || c == '*' || c == '?' ||
           c == '"' || c == '<' || c == '>' || c == '|';
}

static int card_path_utf8_latin1(const char *name, uint32_t len, uint32_t *i_io, char *out_ch) {
    /* Narrow PrFILE2 path API zero-extends 0x80..0xFF as Latin-1:
     * transcode valid 2-byte UTF-8 for U+0080..U+00FF to one byte and
     * fail closed on any codepoint > U+00FF or malformed UTF-8. */
    uint32_t i = *i_io;
    unsigned char c = (unsigned char)name[i];
    if (c != 0xc2u && c != 0xc3u) return 0;
    if (1u >= len - i) return 0;
    unsigned char b = (unsigned char)name[i + 1u];
    if ((b & 0xc0u) != 0x80u) return 0;
    uint32_t cp = ((uint32_t)(c & 0x1fu) << 6) | (uint32_t)(b & 0x3fu);
    if (cp < 0x80u || cp > 0xffu) return 0;
    *out_ch = (char)cp;
    *i_io = i + 2u;
    return 1;
}

static int card_path_prefix(char out[280], const char *name, uint32_t *len_io,
                            uint32_t *src_out, uint32_t *dst_out, int *done_out) {
    uint32_t len = *len_io;
    char boot_drv = fx_port_active_drive();
    *done_out = 0;
    if (len >= 3u && name[1] == ':' && (name[2] == '/' || name[2] == '\\')) {
        char up = (name[0] >= 'a' && name[0] <= 'z') ? (char)(name[0] - 32) : name[0];
        if (up != boot_drv && up != 'A' && up != 'B') return 0;
        out[0] = up;
        out[1] = ':';
        out[2] = '\\';
        *src_out = 3u;
        *dst_out = 3u;
        if (len > 3u && (name[len - 1u] == '/' || name[len - 1u] == '\\') &&
            name[len - 2u] != '/' && name[len - 2u] != '\\')
            --len;
        *len_io = len;
        if (len == 3u) {
            out[3] = 0;
            *done_out = 1;
        }
        return 1;
    } else {
        if (len > 1u && (name[len - 1u] == '/' || name[len - 1u] == '\\') &&
            name[len - 2u] != '/' && name[len - 2u] != '\\')
            --len;
        memcpy(out, "A:\\FENESTRA\\", 12u);
        out[0] = boot_drv;
        *len_io = len;
        *src_out = 0u;
        *dst_out = 12u;
        return 1;
    }
}

static int card_path_n(char out[280], const char *name, uint32_t name_cap) {
    if (!name || !out || !name_cap || name_cap > FX_FILE_PATH_BYTES) return 0;
    uint32_t len = 0u;
    while (len < name_cap && name[len]) ++len;
    if (!len || len >= name_cap) return 0;
    uint32_t src = 0u, dst = 0u;
    int done = 0;
    if (!card_path_prefix(out, name, &len, &src, &dst, &done)) return 0;
    if (done) return 1;
    uint32_t seg_start = src;
    for (uint32_t i = src; i < len;) {
        unsigned char c = (unsigned char)name[i];
        if (card_path_forbidden_char(c)) return 0;
        if (c == '/' || c == '\\') {
            if (!card_path_seg_ok(name + seg_start, i - seg_start) || dst >= 279u) return 0;
            out[dst++] = '\\';
            ++i;
            seg_start = i;
        } else if (c < 0x80u) {
            if (dst >= 279u) return 0;
            out[dst++] = (char)c;
            ++i;
        } else {
            char ch = 0;
            if (dst >= 279u || !card_path_utf8_latin1(name, len, &i, &ch)) return 0;
            out[dst++] = ch;
        }
    }
    if (!card_path_seg_ok(name + seg_start, len - seg_start)) return 0;
    out[dst] = 0;
    return 1;
}

int fxi_res_card_path(char out[280], const char name[64]) {
    return card_path_n(out, name, 64u);
}

static uint32_t directory_u32(const uint8_t *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static FxResult res_file_query(FxPlatformOwner *o, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[3]) return FX_ARGUMENT;
    FxFileInfo info = {
        .abi = 1u,
        .bytes = sizeof(info),
        .operations = 0x1eu | (1u << FX_FILE_QUERY) | (1u << FX_FILE_READ_BUFFER) |
                      (1u << FX_FILE_WRITE_BUFFER) | (1u << FX_FILE_OPEN_EXT),
        .max_chunk = FX_SERVICE_BYTES - (uint32_t)sizeof(FxFileRequest),
        .max_module_bytes = o->module_bytes,
        .path_bytes = FX_FILE_PATH_BYTES,
    };
    if (fxi_res_native(o, "camera.card.seek64")) info.operations |= 1u << FX_FILE_SEEK;
    if (o->module_image) info.operations |= (1u << FX_FILE_READ_MODULE) | (1u << FX_FILE_WRITE_MODULE);
    if (fxi_res_native(o, "camera.card.rename"))
        info.operations |= (1u << FX_FILE_RENAME) | (1u << FX_FILE_RENAME_EXT);
    if (fxi_res_native(o, "camera.card.directory.open") &&
        fxi_res_native(o, "camera.card.directory.next") &&
        fxi_res_native(o, "camera.card.directory.close"))
        info.operations |= (1u << FX_FILE_DIRECTORY_OPEN) | (1u << FX_FILE_DIRECTORY_NEXT) |
                           (1u << FX_FILE_DIRECTORY_CLOSE);
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}

static FxResult res_file_open_ext(FxPlatformOwner *o, FxResState *s,
                                  const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes != sizeof(FxFilePathRequest) || q->arg[3]) return FX_ARGUMENT;
    FxFilePathRequest r;
    memcpy(&r, q->data, sizeof(r));
    if (r.handle || r.mode > FX_FILE_READ_WRITE) return FX_ARGUMENT;
    char path[280];
    if (!card_path_n(path, r.name, FX_FILE_PATH_BYTES) || !path[3]) return FX_ARGUMENT;
    uint32_t flags = r.mode == FX_FILE_READ_ONLY ? 0u
                   : r.mode == FX_FILE_CREATE_EXCLUSIVE ? 0x101u
                   : r.mode == FX_FILE_WRITE_TRUNCATE ? 0x301u
                   : r.mode == FX_FILE_READ_WRITE ? 0x102u
                   : r.flags;
    uint32_t attributes = r.mode == FX_FILE_ORIGINAL_FLAGS ? r.attributes : 0u;
    uintptr_t fn = fxi_res_native(o, "camera.card.open");
    if (!fn) return FX_CAPABILITY;
    void *item = 0;
    uint64_t handle = 0u;
    FxResult res = fxi_res_slot(o, &s->file, &item, &handle);
    if (res != FX_OK) return res;
    int32_t fd = ((int32_t (*)(const char *, uint32_t, uint32_t))fn)(path, flags, attributes);
    FxCapacityClaim claim = fx_capacity_file_open(fx_capacity_find_card_domain(o->capacity), fd);
    if (fd < 0) {
        (void)fx_slot_pool_release(&s->file, handle);
        a->value[3] = (uint32_t)fd;
        return (uint32_t)fd == UINT32_C(0x80000010) ? FX_EMPTY : FX_IO;
    }
    *(FxResFile *)item = (FxResFile){.fd = fd, .mode = r.mode, .id = handle, .claim = claim};
    fxi_res_acquired(s->files, 0u);
    a->value[0] = handle;
    return FX_OK;
}

static FxResult res_file_rename(FxPlatformOwner *o, const FxServiceRequest *q, FxServiceReply *a) {
    char from[280], to[280];
    if (q->arg[3]) return FX_ARGUMENT;
    if (q->arg[2] == FX_FILE_RENAME) {
        if (q->bytes != sizeof(FxFileRename)) return FX_ARGUMENT;
        FxFileRename p;
        memcpy(&p, q->data, sizeof(p));
        if (!fxi_res_card_path(from, p.from) || !from[3] ||
            !fxi_res_card_path(to, p.to) || !to[3])
            return FX_ARGUMENT;
    } else {
        if (q->bytes != sizeof(FxFileRenameExt)) return FX_ARGUMENT;
        FxFileRenameExt p;
        memcpy(&p, q->data, sizeof(p));
        if (!card_path_n(from, p.from, FX_FILE_PATH_BYTES) || !from[3] ||
            !card_path_n(to, p.to, FX_FILE_PATH_BYTES) || !to[3])
            return FX_ARGUMENT;
    }
    uintptr_t fn = fxi_res_native(o, "camera.card.rename");
    if (!fn) return FX_CAPABILITY;
    uint32_t result = ((uint32_t (*)(const char *, const char *))fn)(from, to);
    a->value[3] = result;
    return result ? FX_IO : FX_OK;
}

static FxResult res_file_dir_open(FxPlatformOwner *o, FxResState *s,
                                  const FxServiceRequest *q, FxServiceReply *a) {
    if (q->arg[3] || q->bytes > FX_FILE_PATH_BYTES) return FX_ARGUMENT;
    char dir_path[280];
    if (!q->bytes) {
        memcpy(dir_path, "A:\\FENESTRA", 12u);
        dir_path[0] = fx_port_active_drive();
    } else {
        char req_path[FX_FILE_PATH_BYTES] = {0};
        memcpy(req_path, q->data, q->bytes);
        if (req_path[FX_FILE_PATH_BYTES - 1u] || !card_path_n(dir_path, req_path, FX_FILE_PATH_BYTES))
            return FX_ARGUMENT;
    }
    uintptr_t fn = fxi_res_native(o, "camera.card.directory.open");
    if (!fn) return FX_CAPABILITY;
    void *item = 0;
    uint64_t handle = 0u;
    FxResult r = fxi_res_slot(o, &s->file, &item, &handle);
    if (r != FX_OK) return r;
    int32_t fd = -1;
    uint32_t result = ((uint32_t (*)(const char *, int32_t *))fn)(dir_path, &fd);
    FxCapacityClaim claim = fx_capacity_file_open(
        fx_capacity_find_card_domain(o->capacity), result ? -1 : fd);
    if (result || fd < 0) {
        (void)fx_slot_pool_release(&s->file, handle);
        a->value[3] = result;
        return result == UINT32_C(0x80000010) ? FX_EMPTY : FX_IO;
    }
    *(FxResFile *)item = (FxResFile){.fd = fd, .directory = 1u, .id = handle, .claim = claim};
    fxi_res_acquired(s->files, 0u);
    a->value[0] = handle;
    return FX_OK;
}

static FxResult res_file_dir_step(FxPlatformOwner *o, FxResState *s,
                                  const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes) return FX_ARGUMENT;
    FxResFile *f = fx_slot_pool_get(&s->file, q->arg[3]);
    if (!f || !f->directory) return FX_STALE;
    if (f->uncertain) return FX_CLOSE;
    if (q->arg[2] == FX_FILE_DIRECTORY_CLOSE) return fxi_res_close_file(o, s, f, a);
    uintptr_t fn = fxi_res_native(o, "camera.card.directory.next");
    if (!fn) return FX_CAPABILITY;
    uint8_t raw[0x220] __attribute__((aligned(8))) = {0};
    uint32_t result = ((uint32_t (*)(int32_t, void *))fn)(f->fd, raw);
    a->value[3] = result;
    if (result) return result == UINT32_C(0x80000030) ? FX_EMPTY : FX_IO;
    FxFileDirectoryEntry entry = {
        .bytes = (uint64_t)directory_u32(raw + 0x218u) |
                 (uint64_t)directory_u32(raw + 0x21cu) << 32,
        .attributes = raw[0x20e],
    };
    for (uint32_t i = 0u; i < 255u; ++i)
        entry.name[i] = (uint16_t)((uint16_t)raw[14u + 2u * i] | (uint16_t)raw[15u + 2u * i] << 8);
    entry.name[255] = 0u;
    if (!entry.name[0]) {
        /* Keep empty-LFN SFN fallback strictly ASCII, matching card_safe_format.c,
         * so OEM codepage bytes (>=0x80) are never zero-extended as Latin-1. */
        int sfn_ok = 1;
        uint32_t sfn_len = 0u;
        for (; sfn_len < 12u && raw[sfn_len]; ++sfn_len) {
            uint8_t c = raw[sfn_len];
            if (c < 0x20u || c >= 0x7fu || c == '\\' || c == '/') {
                sfn_ok = 0;
                break;
            }
        }
        if (sfn_ok && sfn_len > 0u && raw[sfn_len] == 0u)
            for (uint32_t i = 0u; i < sfn_len; ++i)
                entry.name[i] = raw[i];
    }
    memcpy(a->data, &entry, sizeof(entry));
    a->bytes = sizeof(entry);
    return FX_OK;
}

static FxResult res_file_io_exec(FxPlatformOwner *o, FxResState *s, FxResFile *f,
                                 uint32_t reading, void *ptr, uint32_t bytes, FxServiceReply *a) {
    if ((reading && (f->mode == FX_FILE_CREATE_EXCLUSIVE || f->mode == FX_FILE_WRITE_TRUNCATE)) ||
        (!reading && f->mode == FX_FILE_READ_ONLY))
        return FX_ARGUMENT;
    uintptr_t fn = fxi_res_native(o, reading ? "camera.card.read" : "camera.card.write");
    if (!fn) return FX_CAPABILITY;
    uint32_t done = 0u;
    uint32_t status = reading
        ? ((uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))fn)(f->fd, ptr, bytes, &done)
        : ((uint32_t (*)(int32_t, const void *, uint32_t, uint32_t *, void *))fn)(f->fd, ptr, bytes, &done, 0);
    a->value[0] = done;
    a->value[3] = status;
    if (done > bytes) {
        f->uncertain = 1u;
        fx_capacity_retain(&f->claim);
        (void)fxi_res_retain_object(&s->file, f->id, s->files, 0u);
        return FX_INTEGRITY;
    }
    return status ? FX_IO : FX_OK;
}

static FxResult res_file_buffer_io(FxPlatformOwner *o, FxResState *s,
                                   const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes != sizeof(FxFileBufferRequest) || q->arg[3]) return FX_ARGUMENT;
    FxFileBufferRequest req;
    memcpy(&req, q->data, sizeof(req));
    FxResFile *f = fx_slot_pool_get(&s->file, req.file_handle);
    if (!f || f->directory) return FX_STALE;
    if (f->uncertain) return FX_CLOSE;
    FxResBuffer *b = fx_slot_pool_get(&s->buffer, req.buffer_handle);
    if (!b || b->released) return FX_STALE;
    if (!req.bytes || req.offset > b->bytes || req.bytes > b->bytes - req.offset) return FX_BOUNDS;
    return res_file_io_exec(o, s, f, (uint32_t)(q->arg[2] == FX_FILE_READ_BUFFER),
                            (uint8_t *)b->address + req.offset, req.bytes, a);
}

static FxResult res_file_module_io(FxPlatformOwner *o, FxResState *s,
                                   const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes != sizeof(FxFileModuleRequest) || q->arg[3]) return FX_ARGUMENT;
    FxFileModuleRequest p;
    memcpy(&p, q->data, sizeof(p));
    FxResFile *f = fx_slot_pool_get(&s->file, p.handle);
    if (!f || f->directory) return FX_STALE;
    if (f->uncertain) return FX_CLOSE;
    if (p.reserved || !p.bytes) return FX_ARGUMENT;
    uint32_t reading = (uint32_t)(q->arg[2] == FX_FILE_READ_MODULE);
    if ((reading && (f->mode == FX_FILE_CREATE_EXCLUSIVE || f->mode == FX_FILE_WRITE_TRUNCATE)) ||
        (!reading && f->mode == FX_FILE_READ_ONLY))
        return FX_ARGUMENT;
    FxResult r = fx_platform_module_range(o, p.address, p.bytes, reading);
    if (r != FX_OK) return r;
    return res_file_io_exec(o, s, f, reading, (void *)(uintptr_t)p.address, p.bytes, a);
}

FxResult fxi_res_extended_file_call(FxPlatformOwner *o, FxResState *s,
                                    const FxServiceRequest *q, FxServiceReply *a) {
    uint64_t op = q->arg[2];
    if (op == FX_FILE_QUERY) return res_file_query(o, q, a);
    if (op == FX_FILE_OPEN_EXT) return res_file_open_ext(o, s, q, a);
    if (op == FX_FILE_RENAME || op == FX_FILE_RENAME_EXT) return res_file_rename(o, q, a);
    if (op == FX_FILE_DIRECTORY_OPEN) return res_file_dir_open(o, s, q, a);
    if (op == FX_FILE_DIRECTORY_NEXT || op == FX_FILE_DIRECTORY_CLOSE) return res_file_dir_step(o, s, q, a);
    if (op == FX_FILE_READ_BUFFER || op == FX_FILE_WRITE_BUFFER) return res_file_buffer_io(o, s, q, a);
    if (op == FX_FILE_READ_MODULE || op == FX_FILE_WRITE_MODULE) return res_file_module_io(o, s, q, a);
    return FX_ARGUMENT;
}
