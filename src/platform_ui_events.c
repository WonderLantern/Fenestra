#include "internal/platform_internal.h"

uint32_t fxi_ui_event_capacity(const FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    uint32_t n = ui ? atomic_load_explicit(&ui->ui_event_capacity, memory_order_acquire) : 0u;
    return n ? n : FX_UI_EVENTS;
}
FxUiEvent *fxi_ui_event(FxPlatformOwner *s, uint32_t index) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    return ui->ui_event_buffer ? &ui->ui_event_buffer[index].event : &ui->events[index];
}
char *fxi_ui_event_text(FxPlatformOwner *s, uint32_t index) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    return ui->ui_event_buffer ? ui->ui_event_buffer[index].text : ui->event_text[index];
}
uint32_t fxi_ui_purge_retired_events(FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    uint32_t kept = 0u, old_count = ui->event_count, cap = fxi_ui_event_capacity(s);
    for (uint32_t i = 0; i < old_count; ++i) {
        FxUiEvent e = *fxi_ui_event(s, (ui->event_head + i) % cap);
        if (!fxi_ui_retired_id(s, e.control)) {
            uint32_t destination = (ui->event_head + kept++) % cap;
            *fxi_ui_event(s, destination) = e;
            if (e.event == FX_INPUT_TEXT)
                memmove(fxi_ui_event_text(s, destination),
                        fxi_ui_event_text(s, (ui->event_head + i) % cap), FX_UI_INPUT_TEXT);
        }
    }
    ui->event_count = kept;
    return old_count - kept;
}
/* Caller owns ui_lock. Append before newer input and after older queued
 * events. A retiring control or terminal owner no longer has a recipient. */
void fxi_ui_flush_cancel(FxPlatformOwner *s) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (atomic_load_explicit(&ui->ui_cancel_state, memory_order_acquire) != 2u) return;
    if (s->phase != FX_OWNER_RUNNING || !fxi_ui_control(s, ui->ui_cancel.control)) {
        atomic_store_explicit(&ui->ui_cancel_state, 0u, memory_order_release);
        return;
    }
    if (ui->event_count == fxi_ui_event_capacity(s) || ui->event_serial == UINT64_MAX) return;
    FxUiEvent event = ui->ui_cancel;
    event.serial = ++ui->event_serial;
    *fxi_ui_event(s, (ui->event_head + ui->event_count) % fxi_ui_event_capacity(s)) = event;
    ++ui->event_count;
    atomic_store_explicit(&ui->ui_cancel_state, 0u, memory_order_release);
}
FxResult fx_ui_defer_cancel(FxPlatformOwner *s, const FxUiControl *observed, uint32_t revision, uint32_t value) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui || !observed || !observed->id || !revision) return FX_ARGUMENT;
    if (s->phase != FX_OWNER_RUNNING) return FX_STATE;
    uint32_t empty = 0u;
    if (!atomic_compare_exchange_strong_explicit(&ui->ui_cancel_state, &empty, 1u, memory_order_acquire,
                                                 memory_order_relaxed))
        return FX_BUSY;
    ui->ui_cancel = (FxUiEvent){0u, observed->id, FX_INPUT_CANCEL, value, revision};
    atomic_store_explicit(&ui->ui_cancel_state, 2u, memory_order_release);
    if (fxi_ui_try_lock(s)) {
        fxi_ui_flush_cancel(s);
        fxi_ui_unlock(s);
    }
    fx_platform_wake(s);
    return FX_OK;
}
static FxResult input(FxPlatformOwner *s, uint32_t id, uint32_t event, uint32_t value,
                      const FxUiControl *observed, uint32_t revision, const char *payload) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    fxi_ui_flush_cancel(s);
    FxUiControl *c = fxi_ui_control(s, id);
    if (!c) return fxi_ui_absent_control(s, id);
    if (!(c->flags & FX_UI_VISIBLE) || !(c->flags & FX_UI_ENABLED)) return FX_EMPTY;
    if (event < FX_INPUT_ACTIVATE || event > FX_INPUT_TEXT ||
        (event == FX_INPUT_TEXT && (!observed || !payload || value >= FX_UI_INPUT_TEXT)))
        return FX_ARGUMENT;
    const FxUiControl *view = observed ? observed : c;
    if (observed && (!revision || view->id != id || view->kind != c->kind || view->parent != c->parent ||
        (view->flags & (FX_UI_ENABLED | FX_UI_VISIBLE)) != (FX_UI_ENABLED | FX_UI_VISIBLE)))
        return FX_STALE;
    if ((view->kind == FX_UI_SWITCH && event == FX_INPUT_CHANGE && value > 1u) ||
        (view->kind == FX_UI_CHOICE && event == FX_INPUT_CHANGE && value >= view->option_count))
        return FX_ARGUMENT;
    if (ui->event_count == fxi_ui_event_capacity(s) || ui->event_serial == UINT64_MAX) {
        atomic_fetch_add(&ui->dropped_inputs, 1u);
        return FX_BUSY;
    }
    FxUiEvent e = {++ui->event_serial, id, event, value, revision};
    uint32_t slot = (ui->event_head + ui->event_count) % fxi_ui_event_capacity(s);
    *fxi_ui_event(s, slot) = e;
    if (event == FX_INPUT_TEXT) {
        memmove(fxi_ui_event_text(s, slot), payload, value + 1u);
        memset(fxi_ui_event_text(s, slot) + value + 1u, 0, FX_UI_INPUT_TEXT - value - 1u);
    }
    ++ui->event_count;
    fx_platform_wake(s);
    if (event == FX_INPUT_CHANGE && (c->kind == FX_UI_SWITCH || c->kind == FX_UI_CHOICE)) {
        uint32_t idx = fxi_ui_control_index(s, c->id);
        int same = 1;
        if (c->kind == FX_UI_CHOICE && observed) {
            uint32_t cur_rev = *fxi_ui_control_revision(s, idx);
            const FxUiControlExt *ext = fxi_ui_control_ext_const(s, idx);
            int has_v2 = (c->option_count > FX_UI_OPTIONS) || (ext != 0);
            same = (cur_rev == revision);
            if (!same && !has_v2) {
                same = (c->option_count == view->option_count &&
                        !memcmp(c->options, view->options, c->option_count * sizeof(c->options[0])));
            }
        }
        if (same) {
            c->value = value;
            fxi_ui_revision_next(s);
            *fxi_ui_control_revision(s, idx) = s->revision;
        }
    }
    return FX_OK;
}
FxResult fx_ui_route(FxPlatformOwner *s, uint32_t id, uint32_t event, uint32_t value) {
    if (!s || s->phase != FX_OWNER_RUNNING) return FX_STATE;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult r = s->phase == FX_OWNER_RUNNING ? input(s, id, event, value, 0, 0u, 0) : FX_STATE;
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_ui_route_observed(FxPlatformOwner *s, const FxUiControl *observed, uint32_t revision,
                              uint32_t event, uint32_t value) {
    if (!s || !observed) return FX_ARGUMENT;
    if (s->phase != FX_OWNER_RUNNING) return FX_STATE;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult r = s->phase == FX_OWNER_RUNNING ? input(s, observed->id, event, value, observed, revision, 0) : FX_STATE;
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_ui_observed_active(FxPlatformOwner *s, const FxUiControl *observed) {
    if (!s || !observed) return FX_ARGUMENT;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult r = FX_OK;
    if (s->phase != FX_OWNER_RUNNING) r = FX_STATE;
    else if (observed->id) {
        const FxUiControl *c = fxi_ui_control(s, observed->id);
        if (!c) r = fxi_ui_absent_control(s, observed->id);
        else if (c->kind != observed->kind || c->parent != observed->parent) r = FX_STALE;
        else if ((c->flags & (FX_UI_ENABLED | FX_UI_VISIBLE)) != (FX_UI_ENABLED | FX_UI_VISIBLE)) r = FX_EMPTY;
    } else if (observed->parent) {
        const FxUiControl *parent = fxi_ui_control(s, observed->parent);
        if (!parent) r = fxi_ui_absent_control(s, observed->parent);
        else if (parent->kind != FX_UI_PAGE) r = FX_INTEGRITY;
        else if (!(parent->flags & FX_UI_VISIBLE)) r = FX_EMPTY;
    }
    fxi_ui_unlock(s);
    return r;
}
FxResult fx_ui_route_text_observed(FxPlatformOwner *s, const FxUiControl *observed, uint32_t revision,
                                   const char *payload, uint32_t bytes) {
    if (!s || !observed || !payload || !bytes || bytes > FX_UI_INPUT_TEXT || payload[bytes - 1u] ||
        !fxi_platform_text(payload, bytes, 1))
        return FX_ARGUMENT;
    for (uint32_t i = 0; i + 1u < bytes; ++i)
        if (!payload[i]) return FX_ARGUMENT;
    if (s->phase != FX_OWNER_RUNNING) return FX_STATE;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult r = s->phase == FX_OWNER_RUNNING
                     ? input(s, observed->id, FX_INPUT_TEXT, bytes - 1u, observed, revision, payload)
                     : FX_STATE;
    fxi_ui_unlock(s);
    return r;
}
static FxResult reference(FxPlatformOwner *s, _Atomic uint32_t *counter, int retain) {
    if (!s) return FX_ARGUMENT;
    if (retain) {
        uint32_t n = atomic_load(counter);
        for (;;) {
            if (s->phase != FX_OWNER_RUNNING && s->phase != FX_OWNER_FINISHED) return FX_STATE;
            if (n == UINT32_MAX) return FX_BUDGET;
            if (atomic_compare_exchange_weak(counter, &n, n + 1u)) break;
        }
        /* Stop publishes its phase before checking the references. Cover a
         * concurrent close/stop without waiting on the worker's UI lock. */
        if (s->phase != FX_OWNER_RUNNING && s->phase != FX_OWNER_FINISHED) {
            atomic_fetch_sub(counter, 1u);
            return FX_STATE;
        }
        return FX_OK;
    }
    uint32_t old = atomic_load(counter);
    while (old && !atomic_compare_exchange_weak(counter, &old, old - 1u)) {
    }
    return old ? FX_OK : FX_STALE;
}
FxResult fx_ui_reference(FxPlatformOwner *s, int retain) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    return ui ? reference(s, &ui->ui_references, retain) : FX_ARGUMENT;
}
FxResult fx_ui_page_reference(FxPlatformOwner *s, int retain) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    return ui ? reference(s, &ui->ui_page_references, retain) : FX_ARGUMENT;
}
FxResult fx_ui_focus_read(const FxPlatformOwner *s, FxUiFocus *out) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui || !out) return FX_ARGUMENT;
    uint64_t word = atomic_load_explicit(&ui->ui_focus, memory_order_acquire);
    *out = (FxUiFocus){.abi = 1u, .bytes = sizeof(*out), .control = (uint32_t)word,
        .foreground = (uint32_t)((word >> 32) & 1u), .epoch = word >> 33,
        .dropped_inputs = atomic_load(&ui->dropped_inputs), .phase = atomic_load(&s->phase)};
    return FX_OK;
}
static void focus_event(FxPlatformOwner *s, uint32_t id, uint32_t event, uint32_t epoch) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui || !id || s->phase != FX_OWNER_RUNNING) return;
    if (!fxi_ui_try_lock(s)) {
        atomic_fetch_add(&ui->dropped_inputs, 1u);
        return;
    }
    if (s->phase == FX_OWNER_RUNNING) {
        FxUiControl *c = fxi_ui_control(s, id);
        FxResult r = c ? input(s, id, event, c->value, 0, 0u, 0) : FX_EMPTY;
        if (r == FX_OK)
            fxi_ui_event(s, (ui->event_head + ui->event_count - 1u) % fxi_ui_event_capacity(s))->reserved = epoch;
    }
    fxi_ui_unlock(s);
}
FxResult fx_ui_focus_open(FxPlatformOwner *s, uint32_t id, uint64_t *token) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui || !token) return FX_ARGUMENT;
    if (s->phase != FX_OWNER_RUNNING && s->phase != FX_OWNER_FINISHED) return FX_STATE;
    uint64_t old = atomic_load_explicit(&ui->ui_focus, memory_order_acquire), next;
    for (;;) {
        if (((old >> 32) & 1u) && (uint32_t)old == id) {
            *token = old;
            return FX_OK;
        }
        if ((old >> 33) == UINT32_C(0x7fffffff)) return FX_BUDGET;
        next = (((old >> 33) + 1u) << 33) | UINT64_C(0x100000000) | id;
        if (atomic_compare_exchange_weak_explicit(&ui->ui_focus, &old, next, memory_order_acq_rel,
                                                  memory_order_acquire))
            break;
    }
    *token = next;
    if ((old >> 32) & 1u) focus_event(s, (uint32_t)old, FX_INPUT_BLUR, (uint32_t)(next >> 33));
    focus_event(s, id, FX_INPUT_FOCUS, (uint32_t)(next >> 33));
    return FX_OK;
}
FxResult fx_ui_focus_close(FxPlatformOwner *s, uint64_t token) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (!ui || !((token >> 32) & 1u)) return FX_ARGUMENT;
    /* Exhaustion forbids another open, but must never prevent the final
     * page from clearing foreground. No future token can reuse this epoch. */
    uint64_t epoch = token >> 33;
    uint64_t next = (epoch + (epoch < UINT32_C(0x7fffffff) ? 1u : 0u)) << 33, expected = token;
    if (!atomic_compare_exchange_strong_explicit(&ui->ui_focus, &expected, next, memory_order_acq_rel,
                                                 memory_order_acquire))
        return FX_STALE;
    focus_event(s, (uint32_t)token, FX_INPUT_BLUR, (uint32_t)(next >> 33));
    return FX_OK;
}
static FxResult poll_event(FxPlatformOwner *s, void *out, uint32_t capacity, uint32_t *bytes) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    *bytes = 0u;
    fxi_ui_flush_cancel(s);
    if (!ui->event_count) return FX_EMPTY;
    const FxUiEvent *event = fxi_ui_event(s, ui->event_head);
    uint32_t size = event->event == FX_INPUT_TEXT ? sizeof(FxUiTextEvent) : sizeof(FxUiEvent);
    if (capacity < size) return FX_BOUNDS; /* Never consume a truncated text result. */
    memcpy(out, event, sizeof(*event));
    if (event->event == FX_INPUT_TEXT)
        memcpy((uint8_t *)out + sizeof(*event), fxi_ui_event_text(s, ui->event_head), FX_UI_INPUT_TEXT);
    ui->event_head = (ui->event_head + 1u) % fxi_ui_event_capacity(s);
    --ui->event_count;
    *bytes = size;
    fxi_ui_flush_cancel(s);
    return FX_OK;
}
FxResult fx_ui_poll_message(FxPlatformOwner *s, void *out, uint32_t capacity, uint32_t *bytes) {
    if (!s || !out || !bytes) return FX_ARGUMENT;
    *bytes = 0u;
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    FxResult result = s->phase == FX_OWNER_RUNNING ? poll_event(s, out, capacity, bytes) : FX_STATE;
    fxi_ui_unlock(s);
    return result;
}
FxResult fx_ui_poll_event(FxPlatformOwner *s, FxUiEvent *out) {
    uint32_t bytes;
    return fx_ui_poll_message(s, out, sizeof(*out), &bytes);
}
/* Caller owns ui_lock. This path runs only on a normal service worker;
 * callback enqueue/peek/pop never allocate or keep a queue element pointer. */
static FxResult ui_queue(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    FxOwnerUi *ui = fxi_owner_ui(s);
    if (q->bytes || q->arg[1] > UINT32_MAX || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    uint32_t wanted = (uint32_t)q->arg[1];
    if (wanted) {
        if (s->phase != FX_OWNER_RUNNING) return FX_STATE;
        uint32_t capacity = FX_UI_EVENTS;
        while (capacity < wanted) {
            if (capacity > FX_UI_EVENT_BUDGET / (2u * (uint32_t)sizeof(FxUiTextEvent))) return FX_BUDGET;
            capacity *= 2u;
        }
        if (capacity < ui->event_count) return FX_BUSY;
        if (capacity != fxi_ui_event_capacity(s)) {
            FxIndexMemory memory = ui->ui_event_memory;
            uint32_t bytes = capacity > FX_UI_EVENTS ? capacity * (uint32_t)sizeof(FxUiTextEvent) : 0u;
            if (bytes > FX_UI_EVENT_BUDGET - ui->ui_event_bytes) return FX_BUDGET;
            FxUiTextEvent *next = 0;
            FxAllocationObserver observer = {0};
            if (bytes) {
                if (!memory.allocate || !memory.release) return FX_CAPABILITY;
                next = memory.allocate(memory.context, bytes);
                if (!next) return FX_BUDGET;
                observer = fx_platform_account_observer(s, "ui.events");
                fx_allocation_observe(observer, bytes, FX_ALLOC_REQUESTED);
                uint32_t overlap = ui->ui_event_bytes + bytes;
                if (ui->ui_event_peak < overlap) ui->ui_event_peak = overlap;
                if (s->phase != FX_OWNER_RUNNING) {
                    memory.release(memory.context, next);
                    fx_allocation_observe(observer, bytes, FX_ALLOC_FREE_PENDING);
                    return FX_STATE;
                }
            }
            for (uint32_t i = 0u; i < ui->event_count; ++i) {
                uint32_t at = (ui->event_head + i) % fxi_ui_event_capacity(s);
                FxUiEvent event = *fxi_ui_event(s, at);
                if (next) {
                    next[i].event = event;
                    if (event.event == FX_INPUT_TEXT)
                        memcpy(next[i].text, fxi_ui_event_text(s, at), FX_UI_INPUT_TEXT);
                } else {
                    ui->events[i] = event;
                    if (event.event == FX_INPUT_TEXT)
                        memcpy(ui->event_text[i], fxi_ui_event_text(s, at), FX_UI_INPUT_TEXT);
                }
            }
            FxUiTextEvent *old = ui->ui_event_buffer;
            uint32_t old_bytes = ui->ui_event_bytes;
            FxAllocationObserver old_observer = ui->ui_event_observer;
            ui->ui_event_buffer = next;
            ui->ui_event_bytes = bytes;
            ui->ui_event_observer = observer;
            ui->event_head = 0u;
            atomic_store_explicit(&ui->ui_event_capacity, capacity, memory_order_release);
            if (next) fx_allocation_observe(observer, bytes, FX_ALLOC_PUBLISHED);
            if (old) {
                memory.release(memory.context, old);
                fx_allocation_observe(old_observer, old_bytes, FX_ALLOC_FREE_PUBLISHED);
            }
        }
        fxi_ui_flush_cancel(s);
    }
    FxUiQueueInfo info = {1u, sizeof(info), fxi_ui_event_capacity(s), ui->event_count, ui->ui_event_bytes,
        ui->ui_event_peak, FX_UI_EVENT_BUDGET, atomic_load(&ui->dropped_inputs), atomic_load(&ui->ui_cancel_state)};
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}
static FxResult ui_query_op(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->arg[0] == FX_UI_QUEUE) {
        if (!fxi_ui_try_lock(s)) return FX_BUSY;
        FxResult result = ui_queue(s, q, a);
        fxi_ui_unlock(s);
        return result;
    }
    if (q->arg[0] == FX_UI_CONTROL_CAPACITY) {
        if (q->bytes || q->arg[1] || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
        if (!fxi_ui_try_lock(s)) return FX_BUSY;
        fxi_ui_control_capacity(s, a);
        fxi_ui_unlock(s);
        return FX_OK;
    }
    if (q->bytes || q->arg[1] || q->arg[2] || q->arg[3]) return FX_ARGUMENT;
    if (q->arg[0] == FX_UI_FOCUS) {
        FxUiFocus focus;
        FxResult r = fx_ui_focus_read(s, &focus);
        if (r == FX_OK) {
            memcpy(a->data, &focus, sizeof(focus));
            a->bytes = sizeof(focus);
        }
        return r;
    }
    if (q->arg[0] == FX_UI_STATUS) {
        if (!fxi_ui_try_lock(s)) return FX_BUSY;
        FxOwnerUi *ui = fxi_owner_ui(s);
        uint64_t focus = atomic_load_explicit(&ui->ui_focus, memory_order_acquire);
        uint64_t submitted = atomic_load_explicit(&ui->ui_submission, memory_order_acquire);
        FxUiStatus status = {1u, sizeof(status), s->revision, (uint32_t)(submitted >> 32), (uint32_t)focus,
            (uint32_t)((focus >> 32) & 1u), (uint32_t)(focus >> 33), (uint32_t)submitted,
            atomic_load(&s->phase), 0u};
        fxi_ui_unlock(s);
        memcpy(a->data, &status, sizeof(status));
        a->bytes = sizeof(status);
        return FX_OK;
    }
    FxUiInfo info = {1u, sizeof(info),
        FX_UI_CAP_ROOT | FX_UI_CAP_FOCUS | FX_UI_CAP_LIVE_ROWS | FX_UI_CAP_LIVE_TITLES |
        FX_UI_CAP_EVENT_REVISION | FX_UI_CAP_LIVE_PICKER | FX_UI_CAP_REMOVE | FX_UI_CAP_REORDER |
        FX_UI_CAP_SUBMISSION | FX_UI_CAP_MODAL | FX_UI_CAP_TEXT_EVENTS | FX_UI_CAP_EDIT |
        FX_UI_CAP_DOCUMENT | FX_UI_CAP_QUEUE | FX_UI_CAP_CONTROL_CAPACITY | FX_UI_CAP_MOVE |
        FX_UI_CAP_V2_UTF8, FX_UI_CONTROLS, fxi_ui_event_capacity(s), FX_UI_MAX_OPTIONS, FX_UI_TEXT_V2, 0u};
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}
FxResult fxi_platform_handle_ui(FxPlatformOwner *s, const FxServiceRequest *q, FxServiceReply *a) {
    uint32_t op = (uint32_t)q->arg[0];
    if (op == FX_UI_QUEUE || op == FX_UI_CONTROL_CAPACITY || op == FX_UI_QUERY ||
        op == FX_UI_FOCUS || op == FX_UI_STATUS)
        return ui_query_op(s, q, a);
    if (!fxi_ui_try_lock(s)) return FX_BUSY;
    if (s->phase != FX_OWNER_RUNNING) {
        fxi_ui_unlock(s);
        return FX_STATE;
    }
    FxOwnerUi *ui = fxi_owner_ui(s);
    FxResult r = FX_ARGUMENT;
    if (op == FX_UI_PUT) {
        if (!q->arg[1] && !q->arg[2] && !q->arg[3]) {
            r = fxi_ui_put(s, q);
            if (r == FX_OK) {
                a->value[0] = s->revision;
                a->value[1] = ui->event_serial;
            }
        }
    } else if (op == FX_UI_HIDE) {
        r = fxi_ui_hide(s, q, a);
    } else if (op == FX_UI_GET) {
        r = fxi_ui_get(s, q, a);
    } else if (op == FX_UI_SET_OPTION) {
        r = fxi_ui_set_option_text(s, q, a);
    } else if (op == FX_UI_REMOVE) {
        if (!q->bytes && q->arg[1] && q->arg[1] <= UINT32_MAX && !q->arg[2] && !q->arg[3])
            r = fxi_ui_remove_controls(s, (uint32_t)q->arg[1], a);
    } else if (op == FX_UI_REORDER) {
        r = fxi_ui_reorder_controls(s, q, a);
    } else if (op == FX_UI_MOVE) {
        r = fxi_ui_move_control(s, q, a);
    } else if (op == FX_UI_POLL) {
        if (!q->bytes && !q->arg[1] && !q->arg[2] && !q->arg[3]) {
            a->value[0] = atomic_load(&ui->dropped_inputs);
            r = poll_event(s, a->data, sizeof(a->data), &a->bytes);
        }
    }
    /* Modules publish controls/poll events. Only the native input service may
     * route input; an EL0 request cannot pretend to be a physical UI event. */
    fxi_ui_unlock(s);
    return r;
}
