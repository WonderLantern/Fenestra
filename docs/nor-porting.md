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

## Remaining native integration

The original resource/model consumer hooks and transparent CPU/DMA mapping
remain separate work. The typed API now supplies native readers, publication,
retention and RAM pointer materialization; opening those bindings does not
install a hook or redirect an original caller. A fully integrated target needs
the original consumer's request/completion ABI, a stable physical-source alias
when its usual VA is already RAM-backed, and that consumer's synchronization.
These must be derived from the matching original image, not another model's
addresses. No particular module's ranges or replacement content are needed to
implement those generic adapters.
