#ifndef FX_Z63_C201_MENU_DATA_H
#define FX_Z63_C201_MENU_DATA_H
#include "fenestra.h"
#include "platform_port_profile.h"
#define FX_Z63_MENU_ROWS 34u
#define FX_Z63_MENU_EVENTS 18u
/* Original ordinary menu navigation, including MENU/application return.
 * The old 42ea8928 modal table disables those contacts by condition. */
#define FX_Z63_MENU_NAVIGATION FX_PORT_MENU_NAV_TABLE
typedef struct {uint32_t word[11];} FxZ63MenuRow;
typedef struct {uint64_t event,callback,condition,next;} FxZ63MenuEvent;
typedef struct {
    uint32_t flags,reserved;uintptr_t header,rows,events;
    uint16_t count,geometry[15];
} FxZ63MenuDescriptor;
typedef struct {
    uint32_t identity,reserved;uintptr_t previous,next,surface,content,callbacks;
    uint16_t count,selected,scroll,other;uint64_t unknown[3];uintptr_t descriptor,tail;
} FxZ63MenuPage;
typedef struct {
    uint32_t text_id,row_id,submenu,reserved;uintptr_t action;uint64_t next;
} FxZ63MenuEntry;
typedef struct {
    FxZ63MenuPage page;FxZ63MenuDescriptor descriptor;uint8_t header[272];
    FxZ63MenuRow rows[FX_Z63_MENU_ROWS];uintptr_t events[FX_Z63_MENU_ROWS],callbacks[5];
    FxZ63MenuEvent handlers[FX_Z63_MENU_ROWS][FX_Z63_MENU_EVENTS];
} FxZ63OwnedMenu;
/* Constructs unpublished RAM metadata using the exact original C201 Setup
 * and navigation records. No allocation, root publication, label fabrication,
 * task start or activation here. Actions are trusted EL1 platform callbacks;
 * module code never supplies these pointers. Text/attributes must be bound
 * and runtime actions qualified before the menu owner publishes a page. */
FxResult fx_z63_menu_construct(FxZ63OwnedMenu *,const FxZ63MenuPage *setup,
                             uint32_t page_id,uint32_t title_id,
                             const FxZ63MenuEntry *,uint32_t count,
                             const uintptr_t callbacks[5]);
#endif
