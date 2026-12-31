#ifndef MOD_FIXTURE_H
#define MOD_FIXTURE_H
#include "fenestra_module.h"
#include <stdint.h>
#include "fenestra_memory.h"
#define N 208u
static void put32(uint8_t *p,uint32_t v){for(unsigned i=0;i<4;i++)p[i]=v>>(8*i);}
static void put64(uint8_t *p,uint64_t v){for(unsigned i=0;i<8;i++)p[i]=v>>(8*i);}
static void seg(uint8_t *p,uint32_t at,uint32_t f,uint32_t n,uint32_t m,uint32_t flags){put32(p,at);put32(p+4,f);put32(p+8,n);put32(p+12,m);put32(p+16,flags);put32(p+20,4096);}
static void make_wlm(uint8_t p[N],const uint8_t target[32],unsigned ver){memset(p,0,N);memcpy(p,"FENESTRA",8);put32(p+8,ver);put32(p+12,128);put32(p+16,FX_ABI);put32(p+20,FX_ISA_AARCH64);memcpy(p+24,target,32);put32(p+88,N);put32(p+92,8192);put32(p+96,0);put32(p+100,2);put32(p+104,1);put32(p+116,ver==4?2:ver>=2?1:0);if(ver==3){put32(p+120,32768);put32(p+124,4096);}seg(p+128,0,192,8,4096,FX_READ|FX_EXECUTE);seg(p+152,4096,200,8,4096,FX_READ|FX_WRITE);put32(p+176,4096);put32(p+180,1);put64(p+184,4);put32(p+192,0xd65f03c0);put32(p+196,0xd65f03c0);fx_sha256(p+128,N-128,p+56);}
#endif
