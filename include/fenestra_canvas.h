#ifndef FENESTRA_CANVAS_H
#define FENESTRA_CANVAS_H
#include <stdint.h>

/* Owned software YYUV+A surface. This is not a physical panel ABI. */
typedef struct {
    uint32_t width, height;
    uint8_t *yyuv, *alpha;
    uint32_t color_stride, alpha_stride;
} FxCanvas;

static inline uint8_t fx_glyph(char c, uint32_t row) {
    if (row >= 7u) return 0u;
    uint64_t g = 0u;
#define FX_G7(r0,r1,r2,r3,r4,r5,r6) \
    ((uint64_t)(r0) | ((uint64_t)(r1)<<8) | ((uint64_t)(r2)<<16) | ((uint64_t)(r3)<<24) | \
     ((uint64_t)(r4)<<32) | ((uint64_t)(r5)<<40) | ((uint64_t)(r6)<<48))
    switch ((uint8_t)c & 127u) {
        case 'A': g=FX_G7(14,17,17,31,17,17,17); break;
        case 'B': g=FX_G7(30,17,17,30,17,17,30); break;
        case 'C': g=FX_G7(14,17,16,16,16,17,14); break;
        case 'D': g=FX_G7(30,17,17,17,17,17,30); break;
        case 'E': g=FX_G7(31,16,16,30,16,16,31); break;
        case 'F': g=FX_G7(31,16,16,30,16,16,16); break;
        case 'G': g=FX_G7(14,17,16,23,17,17,15); break;
        case 'H': g=FX_G7(17,17,17,31,17,17,17); break;
        case 'I': g=FX_G7(14,4,4,4,4,4,14); break;
        case 'J': g=FX_G7(7,2,2,2,18,18,12); break;
        case 'K': g=FX_G7(17,18,20,24,20,18,17); break;
        case 'L': g=FX_G7(16,16,16,16,16,16,31); break;
        case 'M': g=FX_G7(17,27,21,21,17,17,17); break;
        case 'N': g=FX_G7(17,25,21,19,17,17,17); break;
        case 'O': g=FX_G7(14,17,17,17,17,17,14); break;
        case 'P': g=FX_G7(30,17,17,30,16,16,16); break;
        case 'Q': g=FX_G7(14,17,17,17,21,18,13); break;
        case 'R': g=FX_G7(30,17,17,30,20,18,17); break;
        case 'S': g=FX_G7(15,16,16,14,1,1,30); break;
        case 'T': g=FX_G7(31,4,4,4,4,4,4); break;
        case 'U': g=FX_G7(17,17,17,17,17,17,14); break;
        case 'V': g=FX_G7(17,17,17,17,17,10,4); break;
        case 'W': g=FX_G7(17,17,17,21,21,21,10); break;
        case 'X': g=FX_G7(17,17,10,4,10,17,17); break;
        case 'Y': g=FX_G7(17,17,10,4,4,4,4); break;
        case 'Z': g=FX_G7(31,1,2,4,8,16,31); break;
        case '0': g=FX_G7(14,17,19,21,25,17,14); break;
        case '1': g=FX_G7(4,12,4,4,4,4,14); break;
        case '2': g=FX_G7(14,17,1,2,4,8,31); break;
        case '3': g=FX_G7(30,1,1,14,1,1,30); break;
        case '4': g=FX_G7(2,6,10,18,31,2,2); break;
        case '5': g=FX_G7(31,16,16,30,1,1,30); break;
        case '6': g=FX_G7(14,16,16,30,17,17,14); break;
        case '7': g=FX_G7(31,1,2,4,8,8,8); break;
        case '8': g=FX_G7(14,17,17,14,17,17,14); break;
        case '9': g=FX_G7(14,17,17,15,1,1,14); break;
        case 'a': g=FX_G7(0,0,14,1,15,17,15); break;
        case 'b': g=FX_G7(16,16,22,25,17,17,30); break;
        case 'c': g=FX_G7(0,0,14,16,16,17,14); break;
        case 'd': g=FX_G7(1,1,13,19,17,17,15); break;
        case 'e': g=FX_G7(0,0,14,17,31,16,14); break;
        case 'f': g=FX_G7(6,9,8,28,8,8,8); break;
        case 'g': g=FX_G7(0,15,17,17,15,1,14); break;
        case 'h': g=FX_G7(16,16,22,25,17,17,17); break;
        case 'i': g=FX_G7(4,0,12,4,4,4,14); break;
        case 'j': g=FX_G7(2,0,6,2,2,18,12); break;
        case 'k': g=FX_G7(16,16,18,20,24,20,18); break;
        case 'l': g=FX_G7(12,4,4,4,4,4,14); break;
        case 'm': g=FX_G7(0,0,26,21,21,17,17); break;
        case 'n': g=FX_G7(0,0,22,25,17,17,17); break;
        case 'o': g=FX_G7(0,0,14,17,17,17,14); break;
        case 'p': g=FX_G7(0,0,30,17,30,16,16); break;
        case 'q': g=FX_G7(0,0,15,17,15,1,1); break;
        case 'r': g=FX_G7(0,0,22,25,16,16,16); break;
        case 's': g=FX_G7(0,0,15,16,14,1,30); break;
        case 't': g=FX_G7(8,8,28,8,8,9,6); break;
        case 'u': g=FX_G7(0,0,17,17,17,19,13); break;
        case 'v': g=FX_G7(0,0,17,17,17,10,4); break;
        case 'w': g=FX_G7(0,0,17,17,21,21,10); break;
        case 'x': g=FX_G7(0,0,17,10,4,10,17); break;
        case 'y': g=FX_G7(0,0,17,17,15,1,14); break;
        case 'z': g=FX_G7(0,0,31,2,4,8,31); break;
        case '>': g=FX_G7(16,8,4,2,4,8,16); break;
        case '/': g=FX_G7(1,2,2,4,8,8,16); break;
        case '-': g=FX_G7(0,0,0,31,0,0,0); break;
        case '_': g=FX_G7(0,0,0,0,0,0,31); break;
        case '.': g=FX_G7(0,0,0,0,0,12,12); break;
        case ':': g=FX_G7(0,12,12,0,12,12,0); break;
        case '[': g=FX_G7(14,8,8,8,8,8,14); break;
        case ']': g=FX_G7(14,2,2,2,2,2,14); break;
        case '+': g=FX_G7(0,4,4,31,4,4,0); break;
        case '!': g=FX_G7(4,4,4,4,4,0,4); break;
        case '?': g=FX_G7(14,17,1,2,4,0,4); break;
        case '=': g=FX_G7(0,0,31,0,31,0,0); break;
        case '%': g=FX_G7(25,25,2,4,8,19,19); break;
        case '(': g=FX_G7(2,4,8,8,8,4,2); break;
        case ')': g=FX_G7(8,4,2,2,2,4,8); break;
        case ',': g=FX_G7(0,0,0,0,4,4,8); break;
        case '<': g=FX_G7(2,4,8,16,8,4,2); break;
        case '#': g=FX_G7(10,10,31,10,31,10,10); break;
        case '*': g=FX_G7(0,21,14,31,14,21,0); break;
        default: return 0u;
    }
#undef FX_G7
    return (uint8_t)(g >> (row * 8u));
}

static inline uint8_t fx_byte(int32_t n) {
    return (uint8_t)(n < 0 ? 0 : n > 255 ? 255 : n);
}
static inline uint32_t fx_yyuv(uint32_t rgb) {
    int32_t r=(int32_t)((rgb>>16)&255u), g=(int32_t)((rgb>>8)&255u), b=(int32_t)(rgb&255u);
    uint32_t y=(uint32_t)fx_byte((77*r+150*g+29*b)/256);
    uint32_t u=(uint32_t)fx_byte((-43*r-85*g+128*b)/256+128);
    uint32_t v=(uint32_t)fx_byte((128*r-107*g-21*b)/256+128);
    return y | y<<8 | u<<16 | v<<24;
}
static inline int fx_canvas_valid(const FxCanvas *c) {
    return c && c->yyuv && c->alpha && c->width && c->height &&
        c->width <= 1280u && c->height <= 800u && !(c->width&1u) &&
        c->color_stride >= c->width*2u && c->alpha_stride >= c->width;
}
static inline void fx_rect(FxCanvas *c, uint32_t x, uint32_t y,
                           uint32_t w, uint32_t h, uint32_t rgb) {
    uint32_t row, col, packed=fx_yyuv(rgb);
    if (x>=c->width || y>=c->height) return;
    if (w>c->width-x) w=c->width-x;
    if (h>c->height-y) h=c->height-y;
    for (row=y; row<y+h; ++row) {
        uint8_t *p=c->yyuv+(uint64_t)row*c->color_stride;
        for (col=x; col<x+w; ++col) {
            uint32_t pair=(col&~1u)*2u;
            p[pair+(col&1u)]=(uint8_t)packed;
            p[pair+2u]=(uint8_t)(packed>>16);
            p[pair+3u]=(uint8_t)(packed>>24);
        }
    }
}
static inline void fx_clear(FxCanvas *c, uint32_t rgb) {
    uint32_t y,x,packed=fx_yyuv(rgb);
    uint8_t b0=(uint8_t)packed, b1=(uint8_t)(packed>>8), b2=(uint8_t)(packed>>16), b3=(uint8_t)(packed>>24);
    for (y=0; y<c->height; ++y) {
        uint8_t *p=c->yyuv+(uint64_t)y*c->color_stride;
        for (x=0; x<c->width/2u; ++x) {
            uint32_t off=x*4u;
            p[off+0u]=b0; p[off+1u]=b1; p[off+2u]=b2; p[off+3u]=b3;
        }
    }
}
static inline void fx_char(FxCanvas *c, uint32_t x, uint32_t y,
                           char ch, uint32_t scale, uint32_t rgb) {
    uint32_t row,col;
    for (row=0; row<7u; ++row)
        for (col=0; col<5u; ++col)
            if (fx_glyph(ch,row)&(1u<<(4u-col)))
                fx_rect(c,x+col*scale,y+row*scale,scale,scale,rgb);
}
static inline void fx_text(FxCanvas *c, uint32_t x, uint32_t y,
                           const char *s, uint32_t scale, uint32_t rgb) {
    while (*s && x<c->width) { fx_char(c,x,y,*s++,scale,rgb); x+=6u*scale; }
}
#endif
