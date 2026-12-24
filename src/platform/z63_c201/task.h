#ifndef FX_Z63_C201_TASK_H
#define FX_Z63_C201_TASK_H
#include "../common/port_common.h"
typedef FxPortTaskScope FxZ63TaskScope;
#define FX_Z63_TASK_EMPTY FX_PORT_TASK_EMPTY
#define FX_Z63_TASK_CREATED FX_PORT_TASK_CREATED
#define FX_Z63_TASK_RUNNING FX_PORT_TASK_RUNNING
#define FX_Z63_TASK_FAILED FX_PORT_TASK_FAILED
#define fx_z63_task_start fx_port_task_start
#define fx_z63_task_start_ex fx_port_task_start_ex
#define fx_z63_task_delay_ticks fx_port_task_delay_ticks
#endif
