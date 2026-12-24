#ifndef FX_Z9_C532_EXEC_CONTEXT_H
#define FX_Z9_C532_EXEC_CONTEXT_H
#include "../common/port_common.h"
typedef FxPortExecDiagnostics FxZ9ExecDiagnostics;
typedef FxPortExecContext FxZ9ExecContext;
#define fx_z9_exec_call fx_port_exec_call
#define fx_z9_private_fault fx_port_private_fault
#define fx_z9_user_call fx_port_user_call
#define fx_z9_user_return fx_port_user_return
#endif
