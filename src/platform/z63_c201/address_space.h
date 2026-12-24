#ifndef FX_Z63_C201_ADDRESS_SPACE_H
#define FX_Z63_C201_ADDRESS_SPACE_H
#include "../common/port_common.h"
#define FX_Z63_TABLES FX_PORT_TABLES
#define FX_Z63_MAP_READ FX_PORT_MAP_READ
#define FX_Z63_MAP_WRITE FX_PORT_MAP_WRITE
#define FX_Z63_MAP_EXECUTE FX_PORT_MAP_EXECUTE
#define FX_Z63_MAP_USER FX_PORT_MAP_USER
typedef FxPortAddressSpace FxZ63AddressSpace;
#define fx_z63_space_init fx_port_space_init
#define fx_z63_space_map fx_port_space_map
#define fx_z63_space_map_resolved fx_port_space_map_resolved
#define fx_z63_space_seal fx_port_space_seal
#endif
