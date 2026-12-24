#ifndef FX_Z63_C201_EXEC_CONTEXT_H
#define FX_Z63_C201_EXEC_CONTEXT_H
#include "../common/port_common.h"
typedef FxPortExecDiagnostics FxZ63ExecDiagnostics;
typedef FxPortExecContext FxZ63ExecContext;
#define fx_z63_exec_call fx_port_exec_call
#define fx_z63_private_fault fx_port_private_fault
#define fx_z63_user_call fx_port_user_call
#define fx_z63_user_return fx_port_user_return
#endif
