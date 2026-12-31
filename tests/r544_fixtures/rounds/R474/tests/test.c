#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "fenestra_ui_list_sdk.h"
static FxResult publish(FxSdkClient*c,FxServiceModule*a,FxUiListItem*item,FxResult result,uint32_t rev,uint64_t serial,const char*label,int selected){
    assert(fx_sdk_list_item(c,a,3,item,label,selected)==FX_OK);
    const FxServiceRequest*q=&a->exchange->request;
    assert(q->operation==FX_S_UI && q->arg[0]==FX_UI_PUT && q->bytes==sizeof(FxUiControl));
    FxUiControl row;memcpy(&row,q->data,sizeof(row));
    assert(row.abi==1 && row.bytes==sizeof(row) && row.id==item->id && row.parent==3);
    assert(row.kind==FX_UI_ACTION && row.flags==(FX_UI_VISIBLE|FX_UI_ENABLED));
    assert(!strcmp(row.text,selected?"Selected":""));
    FxServiceReply response={.sequence=q->sequence,.result=result,.value={rev,serial}};
    a->exchange->reply=response;
    FxServiceReply copied;
    assert(fx_sdk_take(c,a,&copied)==FX_OK && !c->pending);
    return fx_sdk_list_published(item,&copied);
}
int main(void){
    const FxResult refusals[]={FX_BUSY,FX_TIMEOUT,FX_BUDGET,FX_IO};
    unsigned cycles=0;
    for(unsigned rev=1;rev<=256;rev++)for(unsigned k=0;k<4;k++){
        FxServiceExchange exchange={0};
        FxServiceModule api={.service_abi=FX_SERVICE_ABI,.owner=2,.generation=1,.exchange=&exchange};
        FxSdkClient c={0};FxUiListItem item={.id=37,.revision=rev,.serial=1000+rev,.value=595};
        assert(publish(&c,&api,&item,refusals[k],rev+1,2000+rev,"普通菜单",rev%2)==refusals[k]);
        assert(item.revision==rev && item.serial==1000+rev && item.value==595);
        assert(publish(&c,&api,&item,FX_OK,rev+1,2000+rev,"普通菜单",rev%2)==FX_OK);
        assert(item.revision==rev+1 && item.serial==2000+rev && item.value==595);
        FxUiEvent fresh={.serial=2001+rev,.control=37,.event=FX_INPUT_ACTIVATE,.reserved=rev+1};
        assert(fx_sdk_list_selected(&item,&fresh));cycles++;
    }
    printf("PASS %u actual public SDK UI wire publication failure/retry cycles, 2048 requests\n",cycles);
}
