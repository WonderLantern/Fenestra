#include "fenestra_native_font.h"
#include "fenestra_memory.h"

static FxResult text_bank(FxIndexMemory memory,const FxNativeTextBank *old,const uint8_t *fonts,
        const uintptr_t *attributes,uint32_t stock,uint32_t languages,uint32_t required,
        uint8_t font,uint8_t attribute,FxNativeTextBank **out) {
    if(!out || *out || !memory.allocate || !memory.release || !fonts || !attributes ||
       !stock || !languages || required<stock || required>FX_NATIVE_TEXT_LIMIT)return FX_ARGUMENT;
    uint32_t extra=required-stock,room=64u;
    while(room<extra)room*=2u;
    uint32_t capacity=stock+(room>FX_NATIVE_TEXT_LIMIT-stock?FX_NATIVE_TEXT_LIMIT-stock:room);
    uint64_t roots=(uint64_t)((sizeof(FxNativeTextBank)+7u)&~(size_t)7u);
    uint64_t pointers=roots+(uint64_t)languages*(uint64_t)sizeof(uintptr_t);
    uint64_t bytes64=pointers+(uint64_t)capacity*((uint64_t)languages+1u);
    uint32_t retained=old?old->retained_bytes:0u;
    if(retained>FX_NATIVE_TEXT_BUDGET || bytes64>(uint64_t)(FX_NATIVE_TEXT_BUDGET-retained))return FX_BUDGET;
    for(uint32_t i=0;i<languages;++i)if(!attributes[i])return FX_ARGUMENT;
    uint32_t bytes=(uint32_t)bytes64;
    FxNativeTextBank *bank=memory.allocate(memory.context,bytes);if(!bank)return FX_BUDGET;
    memset(bank,0,(size_t)pointers);bank->previous=old;bank->stock=stock;bank->capacity=capacity;
    bank->languages=languages;bank->bytes=bytes;bank->retained_bytes=retained+bytes;
    bank->font_default=font;bank->attribute_default=attribute;
    bank->attributes=(uintptr_t *)((uint8_t *)bank+roots);
    bank->fonts=(uint8_t *)bank+pointers;
    uint32_t copied=old?old->capacity:stock;
    memcpy(bank->fonts,fonts,copied);memset(bank->fonts+copied,font,capacity-copied);
    for(uint32_t i=0;i<languages;++i) {
        uint8_t *row=bank->fonts+capacity*(i+1u);bank->attributes[i]=(uintptr_t)row;
        memcpy(row,(const void *)attributes[i],copied);memset(row+copied,attribute,capacity-copied);
    }
    *out=bank;return FX_OK;
}
FxResult fx_native_text_bank_create(FxIndexMemory memory,const uint8_t *fonts,const uintptr_t *attributes,
        uint32_t stock,uint32_t languages,uint32_t required,uint8_t font,uint8_t attribute,FxNativeTextBank **out) {
    return text_bank(memory,0,fonts,attributes,stock,languages,required,font,attribute,out);
}
FxResult fx_native_text_bank_grow(FxIndexMemory memory,FxNativeTextBank *old,uint32_t required,FxNativeTextBank **out) {
    if(!out || *out || !old)return FX_ARGUMENT;
    if(required<=old->capacity){*out=old;return FX_OK;}
    return text_bank(memory,old,old->fonts,old->attributes,old->stock,old->languages,required,
        old->font_default,old->attribute_default,out);
}
void fx_native_text_bank_destroy(FxIndexMemory memory,FxNativeTextBank *bank) {
    if(bank && memory.release)memory.release(memory.context,bank);
}

void fx_native_font_enter(FxNativeFont *s, const FxNativeFontProfile *p,
                          const FxTextRegions *regions,const void *request) {
    ((void (*)(void))p->lock)();
    if (!s)
        return;
    uint32_t level = s->depth;
    ++s->depth;
    int want_fallback = 0;
    uintptr_t engine = 0u;
    if (request && regions) {
        /* All adapted requests take the original font configuration, whose
         * source text pointer is at +0x20. No module address is dereferenced. */
        uintptr_t text = *(const uintptr_t *)((const uint8_t *)request + 0x20u);
        if (text && !(text & 1u) && fx_text_regions_contains(regions, text, sizeof(uint16_t), 0)) {
            engine = *(const uintptr_t *)p->engine_root;
            if (engine) want_fallback = 1;
        }
    }
    if (!want_fallback) {
        if (level < 64u) s->active_mask &= ~(UINT64_C(1) << level);
        if (s->saved_valid && s->active) {
            uint32_t rc = ((uint32_t (*)(uintptr_t, uintptr_t, uint32_t))p->select_font)(s->engine, s->saved, 3u);
            s->error = rc;
            if (rc == 0u) s->active = 0u;
        }
        return;
    }
    /* The native engine and its font contexts live for the camera session.
     * Keep the fallback context alive while native layouts can reference it. */
    if (s->engine != engine) {
        if (s->saved_valid && s->active && s->engine)
            s->error = ((uint32_t (*)(uintptr_t, uintptr_t, uint32_t))p->select_font)(s->engine, s->saved, 3u);
        s->engine = engine;
        s->face = 0u;
        s->saved = 0u;
        s->saved_valid = 0u;
        s->active = 0u;
    }
    if (!s->face)
        s->face = ((uintptr_t (*)(uintptr_t, uint32_t, uintptr_t, uint32_t))p->open_font)(
            engine, 0u, p->fallback_data, p->fallback_bytes);
    if (!s->face) {
        s->error = 1u;
        if (level < 64u) s->active_mask &= ~(UINT64_C(1) << level);
        return;
    }
    /* Capture original slot 3 ONLY on the outermost fallback activation so
     * nested recursive font calls never overwrite s->saved with s->face. */
    if (!s->saved_valid) {
        s->saved = *(const uintptr_t *)(engine + 0x100u);
        s->saved_valid = 1u;
    }
    if (!s->active) {
        uint32_t result = ((uint32_t (*)(uintptr_t, uintptr_t, uint32_t))p->select_font)(engine, s->face, 3u);
        s->error = result;
        s->active = result == 0u;
    }
    if (s->active && level < 64u) s->active_mask |= (UINT64_C(1) << level);
}

void fx_native_font_leave(FxNativeFont *s, const FxNativeFontProfile *p) {
    if (s && s->depth > 0u) {
        --s->depth;
        if (s->depth < 64u) s->active_mask &= ~(UINT64_C(1) << s->depth);
        if (s->depth == 0u) {
            if (s->saved_valid) {
                if (s->active) {
                    uint32_t rc = ((uint32_t (*)(uintptr_t, uintptr_t, uint32_t))p->select_font)(s->engine, s->saved, 3u);
                    s->error = rc;
                    if (rc == 0u) {
                        s->active = 0u;
                        s->saved_valid = 0u;
                    }
                } else {
                    s->saved_valid = 0u;
                }
            }
        } else if (s->saved_valid) {
            uint32_t parent_want = (s->depth <= 64u) ? (uint32_t)((s->active_mask >> (s->depth - 1u)) & 1u) : 0u;
            if (parent_want && !s->active && s->face) {
                uint32_t result = ((uint32_t (*)(uintptr_t, uintptr_t, uint32_t))p->select_font)(s->engine, s->face, 3u);
                s->error = result;
                s->active = result == 0u;
            } else if (!parent_want && s->active) {
                uint32_t rc = ((uint32_t (*)(uintptr_t, uintptr_t, uint32_t))p->select_font)(s->engine, s->saved, 3u);
                s->error = rc;
                if (rc == 0u) s->active = 0u;
            }
        }
    }
    ((void (*)(void))p->unlock)();
}

uint32_t fx_native_font_line_metrics(FxNativeFont *s, const FxNativeFontProfile *p,
                                      uintptr_t engine, uintptr_t layout, int32_t dimensions[2]) {
    uint32_t (*measure)(uintptr_t,uintptr_t,int32_t *)=(void *)p->measure;
    uint32_t result=measure(engine,layout,dimensions);
    if(!s || !s->active || result || dimensions[1] || !layout)return result;
    /* This one original call probes the minimum line height. A fallback glyph
     * taller than that box produces a successful empty result; treating zero
     * as glyph height adds the whole minimum as unwanted leading. Retry only
     * this clipped probe, with the original width and a full signed 16.16
     * height range. Ordinary rendering/measurement bounds stay unchanged. */
    const int32_t *bounds=(const int32_t *)(layout+0x10u);
    int32_t saved[2]={bounds[0],bounds[1]},expanded[2]={bounds[0],INT32_MAX};
    if(saved[1]<=0 || saved[1]==INT32_MAX)return result;
    uint32_t (*set)(uintptr_t,uint32_t,const int32_t *)=(void *)p->set_layout;
    if(set(layout,1u,expanded))return result;
    int32_t natural[2]={0,0};uint32_t retry=measure(engine,layout,natural);
    uint32_t restore_rc=set(layout,1u,saved);
    if(restore_rc){s->error=restore_rc;return restore_rc;}
    if(!retry && natural[1]>saved[1]) {dimensions[0]=natural[0];dimensions[1]=natural[1];}
    return result;
}
