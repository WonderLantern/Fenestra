# NOR Port integration

The shared Core implements FNR1 selection, sparse views, consumer snapshots
and contiguous RAM images. Each Port supplies the original-source window and
the original RTOS request-mutex callbacks. Replacement locations and content
come from modules; they are not model-profile fields.

## Original-code evidence

The original image is checked by its complete application hash before these
bindings are generated. `host/inspect_nor_access.py` additionally checks the
mutex creation/store, the five request wrappers' address construction and
lock/completion/unlock calls, and the poll function's return conventions.

| Binding | ZR C1.10 | Z9 C5.32 |
| --- | --- | --- |
| Request mutex RAM slot | `0xa030f0348` | `0xa02f3faf8` |
| Poll mutex | `0x40180004` | `0x40180004` |
| Release mutex | `0x401805a4` | `0x4018058c` |
| Worker entry | `0x40eb21e4` | `0x40ca8850` |
| Callback-request wrapper | `0x40eb2148` | `0x40ca87b4` |

Normal write, erase, device-ID and callback requests hold the mutex until
their worker acknowledges completion. The worker coordinates two peer tasks,
waits for their parked acknowledgements, masks its IRQs, performs the requested
operation, resumes peers, and finally signals completion. This is stronger
than observing a busy flag once. The reader polls the same mutex and performs
only its synchronous aligned loads while holding it.

The callback-request wrapper is recorded as evidence, **not exported or called
by the read service**. CPU parking does not prove that a DMA engine has stopped,
nor that every unrelated MMU writer has finished a transaction.

## Paths that require different adapters

- A copied resource reader can pin one `FxNorReadLease` at admission and apply
  its view to the actual RAM bytes returned by the original reader. Preserve
  the original status, count and asynchronous completion ordering. Do not
  reissue an already completed original read when publication/close is busy.
- A consumer accepting a resource pointer can use `FxNorImage` to prepare a
  complete RAM view. Supply its pointer through that consumer's original
  resource parameter and keep it until native completion. For DMA, preserve
  the original mapping and cache-maintenance operations as well.
- Direct loads or instruction fetches through an unchanged original address
  need an MMU adapter. Static NOR layout records alone are insufficient:
  original application code remaps some addresses to RAM. The existing
  `rtos.mappings` service claims unused VA ranges; it does not replace an
  existing original mapping. No transparent XIP/MMU adapter is installed here.

Do not hook all `memcpy` calls or patch every copy of a NOR byte pattern.
Original settings/update paths may read a resource and subsequently persist
it. A consumer adapter must select the intended resource-reading path, without
changing the bytes seen by persistence or updater consumers. The range recipe
does not, by itself, prove that an arbitrary original caller is read-only.

## Installed resource-pointer route

Card Ports now include one resource-pointer route per target. The original
getter still runs first. A lock-free lookup then substitutes a fully prepared
RAM image **only** for an explicitly published `(caller return PC, resource ID,
original pointer)` match. Unselected calls, invalid resources and original
null results retain the original result. There is no global replacement of
the resource table, its shared cache, `memcpy`, or an MMU entry.

| Original entry | ZR C1.10 | Z9 C5.32 |
| --- | --- | --- |
| Public pointer getter | `0x40f80fa4` | `0x40d700e0` |
| Tail branch routed by Port | `0x40f80fb4` | `0x40d700f0` |
| Original inner reader | `0x40f82cd0` | `0x40d718ac` |
| Descriptor getter | `0x40f80f24` | `0x40d70060` |
| Maximum resource ID | 100 | 95 |

`host/inspect_nor_resource.py` checks each getter's ID bound, table stride,
descriptor lookup, pointer offset, tail branch and descriptor output layout.
It follows the descriptor helper's selected-bank path as well: resource size
comes from resource descriptor +24, selected bank size from bank record +16,
and the wrapper stores those separately at output +20/+24. This avoids
mistaking the packed pair for a single 64-bit size. Both descriptor helpers
are fingerprinted in the binding receipt.
The route preserves LR, stack alignment, x1–x18 and NZCV after the original
reader. Both builds use `-mgeneral-regs-only`; the added lookup does not touch
SIMD registers. The normal card route publication gate retains original
dispatch until installation completes. No replacement exists until a module
has activated, uploaded, verified and committed it.

The generated `native_nor_resource.callers` list contains direct BL return
addresses, not a list of approved read-only consumers. A module must select a
consumer whose downstream use is read-only. **Do not select settings-save,
update, calibration-write or writable-cache consumers.** Reachability alone
does not establish that property. Tail wrappers and descriptor-getter calls
are outside this route; their callers do not acquire replacements accidentally.
The Core does not automatically enable any caller or resource.

See [the module protocol](file-substitution.md#scoped-native-nor-resource-pointers)
for `camera.nor.redirect/v1`. This route covers native CPU resource-pointer
consumers, including consumers retaining pointers after the getter returns.
It does not establish that any particular neural-network loader uses this
getter, or that a replacement's model format is compatible.

## Remaining address-space coverage

Literal NOR loads, instruction fetches, descriptor-getter callers and DMA
engines using hardcoded physical source addresses are not redirected by this
resource-pointer route. A global transparent CPU/DMA overlay remains
unimplemented. Returning an owned RAM pointer is not a DMA mapping operation;
accelerator-specific alignment, mapping, submission and completion still
belong to the consumer adapter. The service cleans prepared RAM to PoC before
publication, but that alone does not establish an accelerator contract.

Where the ordinary NOR VA already maps to RAM, the original-source reader
still rejects it. Supporting that range requires a stable physical-source
alias or verified original backing. No global mapping change or updater
interception is hidden behind this service. Resource ranges and replacement
content remain module inputs, not hardcoded Port lists.
