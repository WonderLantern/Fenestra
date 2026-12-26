#include "fenestra_native_ui_dispatch.h"
#include <assert.h>
#include <stdio.h>
int main(void) {
    FxNativeUiDispatch d={0};
    unsigned total=0;
    const uint32_t intervals[]={1,5,10,16,30,100,1000};
    const uint32_t originals[]={0,1,5,15,16,17,31,100,1000,UINT32_MAX};
    for(uintptr_t task=1;task<=64;task++){
        fx_ui_dispatch_capture(&d,task);
        for(unsigned i=0;i<sizeof intervals/sizeof intervals[0];i++)for(unsigned j=0;j<sizeof originals/sizeof originals[0];j++){
          uint32_t expected=originals[j]<intervals[i]?originals[j]:intervals[i];
          assert(fx_ui_dispatch_wait(&d,task,1,originals[j],intervals[i])==expected);
          assert(fx_ui_dispatch_wait(&d,task,0,originals[j],intervals[i])==originals[j]);
          assert(fx_ui_dispatch_wait(&d,task+100,1,originals[j],intervals[i])==originals[j]);
          total+=3;
        }
    }
    printf("PASS %u ordinary UI wait-cadence cases under focus and current-task changes\n",total);
}
