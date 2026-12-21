#include "fenestra_startup.h"
#include "fenestra_startup_service.h"
#include "fenestra_startup_ui.h"
#include <assert.h>
#include <string.h>

typedef struct {
    uint8_t files[3][128];
    uint32_t sizes[3];
    int present[3];
    uint32_t removes[3];
} FakeCard;

static FxResult card_read(void *ctx, uint32_t slot, uint8_t *out, uint32_t cap, uint32_t *bytes) {
    FakeCard *c = ctx;
    if (slot >= 3u) return FX_ARGUMENT;
    if (!c->present[slot]) {
        *bytes = 0u;
        return FX_EMPTY;
    }
    uint32_t n = c->sizes[slot] < cap ? c->sizes[slot] : cap;
    memcpy(out, c->files[slot], n);
    *bytes = n;
    return FX_OK;
}

static FxResult card_create(void *ctx, uint32_t slot, const uint8_t *data, uint32_t bytes) {
    FakeCard *c = ctx;
    if (slot >= 3u || bytes > sizeof(c->files[slot])) return FX_ARGUMENT;
    if (c->present[slot]) return FX_BUSY;
    memcpy(c->files[slot], data, bytes);
    c->sizes[slot] = bytes;
    c->present[slot] = 1;
    return FX_OK;
}

static FxResult card_remove(void *ctx, uint32_t slot) {
    FakeCard *c = ctx;
    if (slot >= 3u) return FX_ARGUMENT;
    if (!c->present[slot]) return FX_EMPTY;
    c->present[slot] = 0;
    c->sizes[slot] = 0u;
    ++c->removes[slot];
    return FX_OK;
}

static void test_clean_boot_and_shutdown(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    FxStartupIO io = {&card, card_read, card_create, card_remove};
    FxStartup s;

    fx_startup_init(&s, 0);
    assert(fx_startup_inspect(&s, &io) == FX_OK);
    assert(s.phase == FX_STARTUP_READY);
    assert(s.abnormal_flag == 0u);
    assert((s.desired & FX_STARTUP_AUTO) == 0u);

    /* Enable boot-time auto-enable, arm, run, and shut down cleanly. */
    assert(fx_startup_configure(&s, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(s.desired == (FX_STARTUP_DEMO | FX_STARTUP_AUTO));
    assert(fx_startup_arm(&s, &io, 0x12345678ULL) == FX_OK);
    assert(card.present[FX_STARTUP_FLAG] == 1);
    fx_startup_running(&s);
    assert(s.phase == FX_STARTUP_RUNNING);
    assert(fx_startup_clean_shutdown(&s, &io, 1) == FX_OK);
    assert(card.present[FX_STARTUP_FLAG] == 0);

    /* Next boot sees Enable armed (AUTO=1) with no boot.flag. */
    FxStartup next;
    fx_startup_init(&next, 0);
    assert(fx_startup_inspect(&next, &io) == FX_OK);
    assert(next.phase == FX_STARTUP_READY);
    assert(next.abnormal_flag == 0u);
    assert((next.desired & FX_STARTUP_AUTO) != 0u);
}

static void test_boot_flag_only_suppresses_auto_and_enable_clears_it(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    FxStartupIO io = {&card, card_read, card_create, card_remove};
    FxStartup boot1;

    fx_startup_init(&boot1, 0);
    assert(fx_startup_inspect(&boot1, &io) == FX_OK);
    assert(fx_startup_configure(&boot1, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(fx_startup_arm(&boot1, &io, 0xCAFEBABEULL) == FX_OK);
    fx_startup_running(&boot1);
    /* Simulate sudden battery pull: no clean_shutdown, boot.flag remains on card! */
    assert(card.present[FX_STARTUP_FLAG] == 1);

    /* Boot 2: boot.flag suppresses boot-time activation ONLY, phase is READY (Safe mode). */
    FxStartup boot2;
    fx_startup_init(&boot2, 0);
    assert(fx_startup_inspect(&boot2, &io) == FX_OK);
    assert(boot2.phase == FX_STARTUP_READY);
    assert(boot2.abnormal_flag == 1u);
    assert((boot2.desired & FX_STARTUP_AUTO) == 0u);

    /* Toggling Enable On automatically deletes stale boot.flag and clears abnormal_flag. */
    assert(fx_startup_configure(&boot2, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(boot2.abnormal_flag == 0u);
    assert(card.present[FX_STARTUP_FLAG] == 0);
    assert((boot2.desired & FX_STARTUP_AUTO) != 0u);

    /* Boot 3: clean boot-time activation proceeds normally. */
    FxStartup boot3;
    fx_startup_init(&boot3, 0);
    assert(fx_startup_inspect(&boot3, &io) == FX_OK);
    assert(boot3.phase == FX_STARTUP_READY);
    assert(boot3.abnormal_flag == 0u);
    assert((boot3.desired & FX_STARTUP_AUTO) != 0u);
}

static void test_corrupt_boot_flag_allows_immediate_manual_activate(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    FxStartupIO io = {&card, card_read, card_create, card_remove};
    FxStartup setup;

    fx_startup_init(&setup, 0);
    assert(fx_startup_inspect(&setup, &io) == FX_OK);
    assert(fx_startup_configure(&setup, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);

    /* Write an arbitrary / truncated corrupt boot.flag on card. */
    memcpy(card.files[FX_STARTUP_FLAG], "TRUNCATED", 9u);
    card.sizes[FX_STARTUP_FLAG] = 9u;
    card.present[FX_STARTUP_FLAG] = 1;

    FxStartup next;
    fx_startup_init(&next, 0);
    assert(fx_startup_inspect(&next, &io) == FX_OK);
    assert(next.phase == FX_STARTUP_READY);
    assert(next.abnormal_flag == 1u);
    assert((next.desired & FX_STARTUP_AUTO) == 0u);

    /* Manual Activate works immediately without any Clear step, persists Auto=Off,
     * replaces corrupt boot.flag with the live session flag, and cleans up on shutdown. */
    assert(fx_startup_arm(&next, &io, 0x99ULL) == FX_OK);
    assert(next.phase == FX_STARTUP_ARMED);
    assert(next.abnormal_flag == 0u);
    assert(card.present[FX_STARTUP_FLAG] == 1);
    assert(card.sizes[FX_STARTUP_FLAG] == FX_STARTUP_RECORD);
    fx_startup_running(&next);
    assert(fx_startup_clean_shutdown(&next, &io, 1) == FX_OK);
    assert(card.present[FX_STARTUP_FLAG] == 0);

    /* Following boot retains Auto = Off since user chose manual Activate without re-enabling Auto. */
    FxStartup after;
    fx_startup_init(&after, 0);
    assert(fx_startup_inspect(&after, &io) == FX_OK);
    assert(after.abnormal_flag == 0u);
    assert((after.desired & FX_STARTUP_AUTO) == 0u);
}

typedef struct {
    uint32_t activations;
    FxResult activate_result;
    FxResult health_result;
    uint64_t token;
} ServiceMock;

static FxResult mock_activate(void *ctx) {
    ServiceMock *m = ctx;
    ++m->activations;
    return m->activate_result;
}
static FxResult mock_health(void *ctx) { return ((ServiceMock *)ctx)->health_result; }
static FxResult mock_stop(void *ctx, uint32_t ep) { (void)ctx; (void)ep; return FX_OK; }
static uint64_t mock_token(void *ctx) { return ((ServiceMock *)ctx)->token++; }

static void test_startup_service_abnormal_and_auto_clear(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    ServiceMock mock = {0u, FX_OK, FX_OK, 100u};
    FxStartupBackend backend = {&mock, mock_activate, mock_health, mock_stop, mock_token};
    FxStartupService svc;

    /* Session 1: configure Auto = On, then leave a stale boot.flag. */
    fx_startup_service_init(&svc, 0x00090532u, backend);
    svc.io = (FxStartupIO){&card, card_read, card_create, card_remove};
    fx_startup_service_tick(&svc);
    assert(atomic_load(&svc.phase) == FX_STARTUP_READY);
    assert(mock.activations == 0u);
    assert(fx_startup_service_request(&svc, FX_START_AUTO_ON) == FX_OK);
    fx_startup_service_tick(&svc);
    assert((atomic_load(&svc.desired) & FX_STARTUP_AUTO) != 0u);

    memcpy(card.files[FX_STARTUP_FLAG], "STALE", 5u);
    card.sizes[FX_STARTUP_FLAG] = 5u;
    card.present[FX_STARTUP_FLAG] = 1;

    /* Session 2: stale boot.flag suppresses auto-activation, leaves service READY. */
    FxStartupService svc2;
    fx_startup_service_init(&svc2, 0x00090532u, backend);
    svc2.io = (FxStartupIO){&card, card_read, card_create, card_remove};
    fx_startup_service_tick(&svc2);
    assert(atomic_load(&svc2.phase) == FX_STARTUP_READY);
    assert(atomic_load(&svc2.abnormal_flag) == 1u);
    assert((atomic_load(&svc2.desired) & FX_STARTUP_AUTO) == 0u);
    assert(mock.activations == 0u);

    /* Enabling via FX_START_AUTO_ON removes boot.flag and clears abnormal_flag,
     * arming Next On for the following boot without activating mid-session. */
    assert(fx_startup_service_request(&svc2, FX_START_AUTO_ON) == FX_OK);
    fx_startup_service_tick(&svc2);
    assert(atomic_load(&svc2.abnormal_flag) == 0u);
    assert(card.present[FX_STARTUP_FLAG] == 0);
    assert((atomic_load(&svc2.desired) & FX_STARTUP_AUTO) != 0u);
    assert(mock.activations == 0u);
    assert(atomic_load(&svc2.phase) == FX_STARTUP_READY);

    /* Out-of-range service commands (including 0) are rejected cleanly. */
    assert(fx_startup_service_request(&svc2, 0u) == FX_STATE);
    assert(fx_startup_service_request(&svc2, FX_START_RESET + 1u) == FX_STATE);

    /* Session 3: rebooting with Next On cleanly activates during early boot. */
    FxStartupService svc3;
    fx_startup_service_init(&svc3, 0x00090532u, backend);
    svc3.io = (FxStartupIO){&card, card_read, card_create, card_remove};
    fx_startup_service_tick(&svc3);
    assert(mock.activations == 1u);
    assert(atomic_load(&svc3.phase) == FX_STARTUP_RUNNING);

    /* Session 4: if early boot settled with automatic_attempted=1 after I/O
     * failure, a later inspect_requested refreshes READY without activating. */
    card.present[FX_STARTUP_FLAG] = 0;
    FxStartupService svc4;
    fx_startup_service_init(&svc4, 0x00090532u, backend);
    svc4.io = (FxStartupIO){&card, card_read, card_create, card_remove};
    svc4.automatic_attempted = 1u;
    atomic_store(&svc4.inspect_requested, 1u);
    fx_startup_service_tick(&svc4);
    assert(atomic_load(&svc4.phase) == FX_STARTUP_READY);
    assert((atomic_load(&svc4.desired) & FX_STARTUP_AUTO) != 0u);
    assert(mock.activations == 1u);
}

static FxResult failing_create_config(void *ctx, uint32_t slot, const uint8_t *data, uint32_t bytes) {
    if (slot == FX_STARTUP_CFG0 || slot == FX_STARTUP_CFG1) return FX_IO;
    return card_create(ctx, slot, data, bytes);
}

static void test_torn_inactive_config_slot_recovers_cleanly(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    FxStartupIO io = {&card, card_read, card_create, card_remove};
    FxStartup s;

    /* Establish valid config in slot 0 (FX_STARTUP_CFG0). */
    fx_startup_init(&s, 0x00090532u);
    assert(fx_startup_inspect(&s, &io) == FX_OK);
    assert(fx_startup_configure(&s, &io, FX_STARTUP_DEMO) == FX_OK);
    assert(s.slot == 0u);

    /* Simulate a torn/corrupt write left in inactive slot 1 (FX_STARTUP_CFG1). */
    memcpy(card.files[FX_STARTUP_CFG1], "TORN", 4u);
    card.sizes[FX_STARTUP_CFG1] = 4u;
    card.present[FX_STARTUP_CFG1] = 1;

    /* Re-inspect sees valid slot 0 and ignores torn slot 1; configure must overwrite torn slot 1. */
    FxStartup next;
    fx_startup_init(&next, 0x00090532u);
    assert(fx_startup_inspect(&next, &io) == FX_OK);
    assert(next.slot == 0u);
    assert(fx_startup_configure(&next, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(next.slot == 1u);
    assert((next.desired & FX_STARTUP_AUTO) != 0u);
}

static void test_configure_failed_slot_write_preserves_boot_flag(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    FxStartupIO io = {&card, card_read, card_create, card_remove};
    FxStartup s;

    fx_startup_init(&s, 0x00090532u);
    assert(fx_startup_inspect(&s, &io) == FX_OK);
    assert(fx_startup_configure(&s, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(fx_startup_arm(&s, &io, 0x11223344ULL) == FX_OK);
    assert(card.present[FX_STARTUP_FLAG] == 1);

    /* Next boot sees stale boot.flag. */
    FxStartup next;
    fx_startup_init(&next, 0x00090532u);
    assert(fx_startup_inspect(&next, &io) == FX_OK);
    assert(next.abnormal_flag == 1u);

    /* If persisting a changed config slot fails with FX_IO, boot.flag MUST remain intact! */
    FxStartupIO fail_io = {&card, card_read, failing_create_config, card_remove};
    assert(fx_startup_configure(&next, &fail_io, FX_STARTUP_AUTO) == FX_IO);
    assert(card.present[FX_STARTUP_FLAG] == 1);
    assert(next.abnormal_flag == 1u);
}

static FxResult failing_remove_flag(void *ctx, uint32_t slot) {
    if (slot == FX_STARTUP_FLAG) return FX_IO;
    return card_remove(ctx, slot);
}

static void test_partial_recovery_preserves_desired_and_allows_retry(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    ServiceMock mock = {0u, FX_OK, FX_OK, 500u};
    FxStartupBackend backend = {&mock, mock_activate, mock_health, mock_stop, mock_token};

    /* Establish persisted AUTO=1 config and leave a stale boot.flag on card. */
    FxStartup setup;
    FxStartupIO io = {&card, card_read, card_create, card_remove};
    fx_startup_init(&setup, 0x00090532u);
    assert(fx_startup_inspect(&setup, &io) == FX_OK);
    assert(fx_startup_configure(&setup, &io, FX_STARTUP_DEMO | FX_STARTUP_AUTO) == FX_OK);
    assert(fx_startup_arm(&setup, &io, 0x55667788ULL) == FX_OK);
    assert(card.present[FX_STARTUP_FLAG] == 1);

    /* Next boot enters Safe mode (READY, abnormal_flag=1, desired without AUTO). */
    FxStartupService svc;
    fx_startup_service_init(&svc, 0x00090532u, backend);
    svc.io = (FxStartupIO){&card, card_read, card_create, failing_remove_flag};
    fx_startup_service_tick(&svc);
    assert(atomic_load(&svc.phase) == FX_STARTUP_READY);
    assert(atomic_load(&svc.abnormal_flag) == 1u);
    assert((atomic_load(&svc.desired) & FX_STARTUP_AUTO) == 0u);
    assert(atomic_load(&svc.config_error) == (uint32_t)FX_OK);
    assert(fx_startup_enable_state(0, atomic_load(&svc.phase), atomic_load(&svc.desired),
           atomic_load(&svc.abnormal_flag), 0, atomic_load(&svc.config_error), 0, 0, 0) == FX_ENABLE_SAFE_MODE);

    /* START-01 / START-02: config write succeeds, boot.flag unlink fails with FX_IO.
     * In-memory desired MUST NOT advance to AUTO, abnormal_flag stays 1, and
     * config_error surfaces FX_IO -> Save error (never Next On!). */
    assert(fx_startup_service_request(&svc, FX_START_AUTO_ON) == FX_OK);
    fx_startup_service_tick(&svc);
    assert((atomic_load(&svc.desired) & FX_STARTUP_AUTO) == 0u);
    assert(atomic_load(&svc.abnormal_flag) == 1u);
    assert(card.present[FX_STARTUP_FLAG] == 1);
    assert(atomic_load(&svc.config_error) == (uint32_t)FX_IO);
    assert(fx_startup_enable_state(0, atomic_load(&svc.phase), atomic_load(&svc.desired),
           atomic_load(&svc.abnormal_flag), 0, atomic_load(&svc.config_error), 0, 0, 0) == FX_ENABLE_SAVE_ERROR);
    /* Even with config_error cleared, stale abnormal_flag prevents Next On. */
    assert(fx_startup_enable_state(0, atomic_load(&svc.phase), FX_STARTUP_AUTO,
           atomic_load(&svc.abnormal_flag), 0, FX_OK, 0, 0, 0) == FX_ENABLE_SAFE_MODE);

    /* Clearing the unlink fault and retrying Enable naturally unlinks boot.flag and clears config_error. */
    svc.io.remove = card_remove;
    assert(fx_startup_service_request(&svc, FX_START_AUTO_ON) == FX_OK);
    fx_startup_service_tick(&svc);
    assert((atomic_load(&svc.desired) & FX_STARTUP_AUTO) != 0u);
    assert(atomic_load(&svc.abnormal_flag) == 0u);
    assert(card.present[FX_STARTUP_FLAG] == 0);
    assert(atomic_load(&svc.config_error) == (uint32_t)FX_OK);
    assert(fx_startup_enable_state(0, atomic_load(&svc.phase), atomic_load(&svc.desired),
           atomic_load(&svc.abnormal_flag), 0, atomic_load(&svc.config_error), 0, 0, 0) == FX_ENABLE_NEXT_ON);
}

static void test_reset_preserves_abnormal_flag(void) {
    FakeCard card;
    memset(&card, 0, sizeof(card));
    FxStartupIO io = {&card, card_read, card_create, card_remove};

    /* Corrupt BOTH config slots (so inspect fails with FX_INTEGRITY) AND leave boot.flag present. */
    memcpy(card.files[FX_STARTUP_CFG0], "BAD0", 4u);
    card.sizes[FX_STARTUP_CFG0] = 4u;
    card.present[FX_STARTUP_CFG0] = 1;
    memcpy(card.files[FX_STARTUP_CFG1], "BAD1", 4u);
    card.sizes[FX_STARTUP_CFG1] = 4u;
    card.present[FX_STARTUP_CFG1] = 1;
    memcpy(card.files[FX_STARTUP_FLAG], "CRASH", 5u);
    card.sizes[FX_STARTUP_FLAG] = 5u;
    card.present[FX_STARTUP_FLAG] = 1;

    FxStartup s;
    fx_startup_init(&s, 0x00090532u);
    assert(fx_startup_inspect(&s, &io) == FX_INTEGRITY);
    assert(s.phase == FX_STARTUP_IO_ERROR && s.error == FX_INTEGRITY);

    /* START-04: Reset settings rewrites clean AUTO=0 config while preserving abnormal_flag=1 (Safe mode). */
    assert(fx_startup_reset(&s, &io, FX_STARTUP_DEMO) == FX_OK);
    assert(s.phase == FX_STARTUP_READY);
    assert((s.desired & FX_STARTUP_AUTO) == 0u);
    assert(s.abnormal_flag == 1u);
    assert(card.present[FX_STARTUP_FLAG] == 1);
    assert(fx_startup_enable_state(0, s.phase, s.desired, s.abnormal_flag, 0, FX_OK, 0, 0, 0) == FX_ENABLE_SAFE_MODE);
}

int main(void) {
    test_clean_boot_and_shutdown();
    test_boot_flag_only_suppresses_auto_and_enable_clears_it();
    test_corrupt_boot_flag_allows_immediate_manual_activate();
    test_startup_service_abnormal_and_auto_clear();
    test_torn_inactive_config_slot_recovers_cleanly();
    test_configure_failed_slot_write_preserves_boot_flag();
    test_partial_recovery_preserves_desired_and_allows_retry();
    test_reset_preserves_abnormal_flag();
    return 0;
}
