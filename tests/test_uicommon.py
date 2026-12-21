# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Tests for lib.ui.uicommon: the shared helpers every custom
`WindowXML` screen (`HomeWindow`, the coverflow,
...) builds on - `BACK_ACTIONS`, `dismiss_busy_dialog()`, `addon_skin_path()`,
`open_window()`, `BaseWindow`, `ModalStackWindow`, and
`close_windows_for_playback()` - exercised against the shared fake
xbmc/xbmcgui stubs in tests/kodistubs (no real Kodi runtime, no network).

lib.ui.uicommon imports xbmc/xbmcgui at module scope (`class BaseWindow
(xbmcgui.WindowXML)`, `xbmc.executebuiltin(...)` inside
dismiss_busy_dialog()), so load_uicommon reloads it fresh each call
alongside lib.ui.compat (addon_skin_path()'s `ADDON`) and lib.ui.dialogs
(busy_dialog()'s function-local `RivuletBusy` import - see that
function's own comment for why it isn't a module-scope import).

BaseWindow is also the shared base for HomeWindow/
StreamsWindow/AddonsWindow/SearchWindow's back-navigation onAction() -
see each module's own docstring - but it is exercised directly here too,
the same way tests/test_infowindow.py drives ShowcaseWindow.onInit()/
onClick()/onAction() without a real modal loop.

`ModalStackWindow`/`close_windows_for_playback()` are the fix for a real
device bug: every Rivulet screen is an `xbmcgui.WindowXMLDialog`, and
Kodi routes ALL input to whichever dialog is topmost rather than to
`fullscreenvideo`, so playing a stream while any ancestor screen is
still open underneath left play/pause and the OSD dead until the user
backed all the way out. `close_windows_for_playback()` is exercised
directly against `_MODAL_WINDOW_STACK` with tiny local `_StackWindow`
fakes (only `.close()`/`._closed_for_playback` matter to it);
`ModalStackWindow.doModal()`'s push/pop-registry and reopen-after-
force-close loop is exercised through `BaseWindow` (the mixin's real
host) with the fake `xbmcgui.WindowXMLDialog.doModal()` monkeypatched
per test to script what a nested doModal()/onClick() callback did
during that call - new `xbmc.Monitor().abortRequested()` support in
tests/kodistubs backs the "Kodi is shutting down" case.
"""
import contextlib
import time

import pytest

from tests.kodistubs import install_kodi_stubs

_RELOAD_MODULE_NAMES = ('lib.ui.compat', 'lib.ui.uicommon', 'lib.ui.dialogs')


@pytest.fixture
def load_uicommon():
    """Factory fixture: `load_uicommon(addon_info=None)` installs fresh
    stubs (via tests.kodistubs.install_kodi_stubs) reloading lib.ui.compat/
    lib.ui.uicommon, and returns a namespace with `.uicommon`, `.compat`,
    and `.env`. Every call is torn down automatically, in reverse order,
    at test end.
    """
    with contextlib.ExitStack() as stack:
        def _load(addon_info=None):
            return stack.enter_context(install_kodi_stubs(
                reload=_RELOAD_MODULE_NAMES,
                addon_info=addon_info,
            ))

        yield _load


# ---------------------------------------------------------------------------
# dismiss_busy_dialog()
# ---------------------------------------------------------------------------


def test_dismiss_busy_dialog_closes_every_dialog(load_uicommon):
    ctx = load_uicommon()

    ctx.uicommon.dismiss_busy_dialog()

    assert ctx.env.executed_builtins == ['Dialog.Close(all, true)']


class _FakeAction:
    """Minimal `xbmcgui.Action`-shaped stand-in: only `getId()` is used
    by `RivuletBusy`'s `onAction()`. Built directly rather than
    importing the fake `xbmcgui` module, matching test_dialogs.py's own
    convention."""

    def __init__(self, action_id):
        self._id = action_id

    def getId(self):
        return self._id


# ---------------------------------------------------------------------------
# busy_dialog()
# ---------------------------------------------------------------------------


def test_busy_dialog_creates_and_updates_on_enter_then_closes_on_normal_exit(load_uicommon):
    ctx = load_uicommon()
    d = ctx.dialogs

    with ctx.uicommon.busy_dialog('My Heading', 'my message') as dialog:
        window = dialog._window
        assert window.getControl(d.BUSY_HEADING).label == 'My Heading'
        assert window.getControl(d.BUSY_MESSAGE).label == 'my message'
        assert window.closed is False

    assert window.closed is True


def test_busy_dialog_defaults_message_to_empty_string(load_uicommon):
    ctx = load_uicommon()

    with ctx.uicommon.busy_dialog('My Heading') as dialog:
        assert dialog._window.getControl(ctx.dialogs.BUSY_MESSAGE).label == ''


def test_busy_dialog_yields_the_dialog_for_progress_updates_and_cancellation(load_uicommon):
    ctx = load_uicommon()

    with ctx.uicommon.busy_dialog('My Heading', 'my message') as dialog:
        dialog.update(42, 'progress')
        assert dialog._window.getControl(ctx.dialogs.BUSY_MESSAGE).label == 'progress'
        assert dialog.iscanceled() is False

        dialog._window.onAction(_FakeAction(92))  # ACTION_NAV_BACK

        assert dialog.iscanceled() is True


def test_busy_dialog_closes_the_dialog_even_when_the_body_raises(load_uicommon):
    ctx = load_uicommon()
    windows = []

    class _MarkerError(Exception):
        pass

    with pytest.raises(_MarkerError):
        with ctx.uicommon.busy_dialog('My Heading', 'my message') as dialog:
            windows.append(dialog._window)
            raise _MarkerError('boom')

    assert windows[0].closed is True


def test_busy_dialog_whose_show_raises_does_not_leave_a_transient_registered(load_uicommon, monkeypatch):
    """`create()` registers the dialog before `show()`; a raise in between used to
    skip `close()`, and the stale registration swallowed every later Back."""
    ctx = load_uicommon()
    uicommon = ctx.uicommon

    class _ShowFailed(Exception):
        pass

    def _boom(self):
        raise _ShowFailed()

    monkeypatch.setattr(ctx.dialogs._TransientDialog, 'show', _boom)

    with pytest.raises(_ShowFailed):
        with uicommon.busy_dialog('My Heading'):
            pass  # pragma: no cover - create() raised first

    assert uicommon._TRANSIENT_DIALOGS == []


# ---------------------------------------------------------------------------
# addon_skin_path()
# ---------------------------------------------------------------------------


def test_addon_skin_path_returns_the_addons_own_install_path(load_uicommon):
    ctx = load_uicommon(addon_info={'path': 'special://home/addons/plugin.video.rivulet'})

    assert ctx.uicommon.addon_skin_path() == 'special://home/addons/plugin.video.rivulet'


# ---------------------------------------------------------------------------
# open_window()
# ---------------------------------------------------------------------------


def test_open_window_builds_against_the_skin_quadruple_and_forwards_extra_args(load_uicommon):
    ctx = load_uicommon(addon_info={'path': '/addon/path'})
    captured = {}

    class DummyWindow:
        def __init__(self, *args, **kwargs):
            captured['args'] = args
            captured['kwargs'] = kwargs

    result = ctx.uicommon.open_window(DummyWindow, 'Some.xml', 'extra-positional', flag=True)

    assert captured['args'] == ('Some.xml', '/addon/path', 'Default', '1080i', 'extra-positional')
    assert captured['kwargs'] == {'flag': True}
    assert isinstance(result, DummyWindow)


def test_open_window_with_no_extra_args_passes_only_the_skin_quadruple(load_uicommon):
    ctx = load_uicommon(addon_info={'path': '/addon/path'})
    captured = {}

    class DummyWindow:
        def __init__(self, *args, **kwargs):
            captured['args'] = args
            captured['kwargs'] = kwargs

    ctx.uicommon.open_window(DummyWindow, 'Some.xml')

    assert captured['args'] == ('Some.xml', '/addon/path', 'Default', '1080i')
    assert captured['kwargs'] == {}


# ---------------------------------------------------------------------------
# close_windows_for_playback() - force-closes every OTHER live screen so
# Kodi's player is the only modal thing left standing (see the module
# docstring). Exercised directly against `_MODAL_WINDOW_STACK` with tiny
# local `_StackWindow` fakes rather than real `BaseWindow` instances -
# only `.close()`/`._closed_for_playback` matter to this function.
# ---------------------------------------------------------------------------


class _StackWindow:
    """Minimal stand-in for a live `ModalStackWindow`-mixed screen:
    records `close()` calls into a shared `order` list (so a test can
    assert the closing order) and optionally raises from `close()`, to
    prove one broken screen can't block the rest of the teardown."""

    def __init__(self, name, order, raise_on_close=False):
        self.name = name
        self.order = order
        self.raise_on_close = raise_on_close
        self._closed_for_playback = False
        self.close_calls = 0

    def close(self):
        self.close_calls += 1
        self.order.append(self.name)
        if self.raise_on_close:
            raise RuntimeError('close failed: %s' % self.name)


def test_close_windows_for_playback_closes_every_window_but_excluded_innermost_first(load_uicommon):
    ctx = load_uicommon()
    order = []
    outer = _StackWindow('outer', order)
    middle = _StackWindow('middle', order)
    inner = _StackWindow('inner', order)
    ctx.uicommon._MODAL_WINDOW_STACK.extend([outer, middle, inner])

    ctx.uicommon.close_windows_for_playback(exclude=middle)

    assert order == ['inner', 'outer']  # innermost first, middle skipped entirely
    assert middle.close_calls == 0
    assert middle._closed_for_playback is False
    assert outer._closed_for_playback is True
    assert inner._closed_for_playback is True


def test_close_windows_for_playback_with_no_exclude_closes_the_whole_stack(load_uicommon):
    ctx = load_uicommon()
    order = []
    outer = _StackWindow('outer', order)
    inner = _StackWindow('inner', order)
    ctx.uicommon._MODAL_WINDOW_STACK.extend([outer, inner])

    ctx.uicommon.close_windows_for_playback()

    assert order == ['inner', 'outer']


def test_close_windows_for_playback_a_broken_close_does_not_block_the_rest(load_uicommon):
    ctx = load_uicommon()
    import xbmc
    order = []
    outer = _StackWindow('outer', order)
    middle = _StackWindow('middle', order, raise_on_close=True)
    ctx.uicommon._MODAL_WINDOW_STACK.extend([outer, middle])

    ctx.uicommon.close_windows_for_playback()

    assert order == ['middle', 'outer']  # middle's close() raised but outer still got closed
    assert outer.close_calls == 1
    assert middle._closed_for_playback is True  # marked even though close() blew up
    warnings = [msg for msg, lvl in ctx.env.log_calls if lvl == xbmc.LOGWARNING]
    assert len(warnings) == 1
    assert 'close failed: middle' in warnings[0]


# ---------------------------------------------------------------------------
# ModalStackWindow.doModal() - the registry push/pop and the "was I
# force-closed for playback" reopen loop. `BaseWindow` mixes this in, so
# it's exercised through `ctx.uicommon.BaseWindow` directly; the fake
# `xbmcgui.WindowXMLDialog.doModal()` (a no-op call counter) is
# monkeypatched per-test to script what happened during that call, the
# same way a real nested doModal()/onClick() callback would mutate
# `_closed_for_playback` out from under this frame.
# ---------------------------------------------------------------------------


def _make_stack_window(uicommon_mod):
    return uicommon_mod.BaseWindow('Some.xml', '/addon/path', 'Default', '1080i')


def test_domodal_pushes_itself_then_pops_on_a_normal_return(load_uicommon, monkeypatch):
    ctx = load_uicommon()
    win = _make_stack_window(ctx.uicommon)
    stack_during_call = []
    monkeypatch.setattr(
        ctx.uicommon.xbmcgui.WindowXMLDialog, 'doModal',
        lambda self: stack_during_call.append(list(ctx.uicommon._MODAL_WINDOW_STACK)),
    )

    win.doModal()

    assert stack_during_call == [[win]]
    assert ctx.uicommon._MODAL_WINDOW_STACK == []


def test_domodal_pops_itself_even_when_the_call_raises(load_uicommon, monkeypatch):
    ctx = load_uicommon()
    win = _make_stack_window(ctx.uicommon)

    class _MarkerError(Exception):
        pass

    def fake_super_domodal(self):
        raise _MarkerError('boom')

    monkeypatch.setattr(ctx.uicommon.xbmcgui.WindowXMLDialog, 'doModal', fake_super_domodal)

    with pytest.raises(_MarkerError):
        win.doModal()

    assert ctx.uicommon._MODAL_WINDOW_STACK == []


def test_domodal_reopens_exactly_once_after_being_force_closed_then_stops(load_uicommon, monkeypatch):
    ctx = load_uicommon()
    win = _make_stack_window(ctx.uicommon)
    calls = []

    def fake_super_domodal(self):
        calls.append(1)
        if len(calls) == 1:
            self._closed_for_playback = True  # simulates close_windows_for_playback() mid-call

    monkeypatch.setattr(ctx.uicommon.xbmcgui.WindowXMLDialog, 'doModal', fake_super_domodal)

    win.doModal()

    assert len(calls) == 2  # the original call, plus exactly one reopen - never a third
    assert win._closed_for_playback is False
    assert ctx.uicommon._MODAL_WINDOW_STACK == []


def test_domodal_resets_the_window_before_each_reopen_only(load_uicommon, monkeypatch):
    """A screen's close() flags must be undone before the reopen (only
    onInit re-runs on the reused object), and never on the first open."""
    ctx = load_uicommon()
    win = _make_stack_window(ctx.uicommon)
    events = []
    monkeypatch.setattr(type(win), '_reset_for_reopen', lambda self: events.append('reset'))

    def fake_super_domodal(self):
        events.append('open')
        if events == ['open']:
            self._closed_for_playback = True

    monkeypatch.setattr(ctx.uicommon.xbmcgui.WindowXMLDialog, 'doModal', fake_super_domodal)

    win.doModal()

    assert events == ['open', 'reset', 'open']


def test_domodal_does_not_reopen_a_window_the_user_closed_normally(load_uicommon, monkeypatch):
    ctx = load_uicommon()
    win = _make_stack_window(ctx.uicommon)
    calls = []
    monkeypatch.setattr(ctx.uicommon.xbmcgui.WindowXMLDialog, 'doModal', lambda self: calls.append(1))

    win.doModal()

    assert calls == [1]  # never reopened - _closed_for_playback was never set


def test_domodal_does_not_reopen_when_kodi_is_shutting_down(load_uicommon, monkeypatch):
    ctx = load_uicommon()
    ctx.env.monitor_abort_requested = True
    win = _make_stack_window(ctx.uicommon)
    calls = []

    def fake_super_domodal(self):
        calls.append(1)
        self._closed_for_playback = True  # force-closed every time, but Kodi is exiting

    monkeypatch.setattr(ctx.uicommon.xbmcgui.WindowXMLDialog, 'doModal', fake_super_domodal)

    win.doModal()

    assert calls == [1]  # abortRequested() stopped the loop before a 2nd attempt
    assert win._closed_for_playback is True  # left set - nothing left to reopen into
    assert ctx.uicommon._MODAL_WINDOW_STACK == []


# ---------------------------------------------------------------------------
# UI phases (addon / player): the marker, the input gate, the heartbeat
# ---------------------------------------------------------------------------
#
# Phase `player` = every Rivulet screen closed, Kodi's VideoPlayer/OSD owns
# the input. Rivulet must be silent then: no screen reacts to a (stale,
# queued) Back/click, and a Kodi refresh of the plugin root is a no-op.


class _ProbeWindow:
    """Built per test on the freshly reloaded uicommon: a screen defining
    its own onAction/onClick/onInit, the way HomeWindow/DetailWindow do."""

    @staticmethod
    def build(uicommon_mod):
        class Probe(uicommon_mod.BaseWindow):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.clicks = []
                self.actions = []
                self.inits = 0

            def onInit(self):
                self.inits += 1

            @uicommon_mod.gated_input
            def onClick(self, control_id):
                self.clicks.append(control_id)

            @uicommon_mod.gated_input
            def onAction(self, action):
                self.actions.append(action.getId())
                super().onAction(action)

        return Probe('Some.xml', '/addon/path', 'Default', '1080i')


def test_phase_defaults_to_addon_and_input_is_live(load_uicommon):
    ctx = load_uicommon()
    assert ctx.uicommon.input_suppressed() is False


def test_begin_and_end_player_phase_flip_the_flag_and_publish_it(load_uicommon):
    ctx = load_uicommon()
    props = ctx.env.window_properties

    ctx.uicommon.begin_player_phase()
    assert ctx.uicommon.input_suppressed() is True
    assert props[10000]['rivulet.ui.phase'] == 'player'

    ctx.uicommon.end_player_phase()
    assert ctx.uicommon.input_suppressed() is False
    assert props[10000]['rivulet.ui.phase'] == 'addon'

    ctx.uicommon.end_player_phase()  # idempotent
    assert ctx.uicommon.input_suppressed() is False


def test_close_windows_for_playback_enters_the_player_phase_even_with_no_screens(load_uicommon):
    ctx = load_uicommon()
    assert ctx.uicommon._MODAL_WINDOW_STACK == []

    ctx.uicommon.close_windows_for_playback()

    assert ctx.uicommon.input_suppressed() is True
    assert ctx.env.window_properties[10000]['rivulet.ui.phase'] == 'player'


def test_screens_ignore_queued_back_and_clicks_during_the_player_phase(load_uicommon):
    ctx = load_uicommon()
    import xbmcgui
    win = _ProbeWindow.build(ctx.uicommon)

    ctx.uicommon.begin_player_phase()
    win.onAction(xbmcgui.Action(92))  # a Back queued before the handoff, replayed by waitForAbort()
    win.onClick(30002)

    assert win.actions == [] and win.clicks == []  # neither callback body ran
    assert win.closed is False  # nor BaseWindow's own back handling

    ctx.uicommon.end_player_phase()
    win.onClick(30002)
    win.onAction(xbmcgui.Action(92))

    assert win.clicks == [30002]
    assert win.actions == [92]
    assert win.closed is True  # input is live again in phase 3


def test_the_input_gate_covers_every_stack_screen_class_and_leaves_oninit_alone(load_uicommon):
    ctx = load_uicommon()
    win = _ProbeWindow.build(ctx.uicommon)

    ctx.uicommon.begin_player_phase()
    win.onInit()  # building a screen is not input

    assert win.inits == 1

    class Direct(ctx.uicommon.ModalStackWindow, ctx.uicommon.xbmcgui.WindowXMLDialog):
        # DetailWindow/ShowcaseWindow shape: the mixin without BaseWindow.
        @ctx.uicommon.gated_input
        def onClick(self, control_id):
            raise AssertionError('must not run during the player phase')

    Direct('Some.xml', '/addon/path', 'Default', '1080i').onClick(1)


def test_an_ungated_input_callback_fails_at_class_creation(load_uicommon):
    # A forgotten @gated_input must not silently leave a screen live during
    # the player phase; __init_subclass__ can only check, not patch the
    # class (Kodi 22's SWIG metatype forbids class writes, issue #64).
    ctx = load_uicommon()

    with pytest.raises(TypeError, match=r'Forgot\.onAction must be decorated with @gated_input'):
        class Forgot(ctx.uicommon.BaseWindow):
            def onAction(self, action):
                pass


def test_domodal_ends_the_player_phase_so_a_missed_end_can_never_leave_screens_deaf(
    load_uicommon, monkeypatch,
):
    ctx = load_uicommon()
    win = _make_stack_window(ctx.uicommon)
    ctx.uicommon.begin_player_phase()
    seen = []
    monkeypatch.setattr(
        ctx.uicommon.xbmcgui.WindowXMLDialog, 'doModal',
        lambda self: seen.append(ctx.uicommon.input_suppressed()),
    )

    win.doModal()

    assert seen == [False]  # a screen on screen means phase 3


def test_ui_owner_alive_is_false_without_a_stamp_or_with_a_garbled_one(load_uicommon):
    ctx = load_uicommon()
    assert ctx.uicommon.ui_owner_alive() is False
    ctx.env.window_properties[10000] = {'rivulet.ui.heartbeat': 'no-separator'}
    assert ctx.uicommon.ui_owner_alive() is False
    ctx.env.window_properties[10000] = {'rivulet.ui.heartbeat': 'tok|not-a-number'}
    assert ctx.uicommon.ui_owner_alive() is False


@pytest.mark.parametrize('age,alive', [(0.0, True), (9.0, True), (11.0, False), (3600.0, False),
                                       (-5.0, True), (-3600.0, False)])
def test_ui_owner_alive_honours_the_age_limit_in_both_directions(load_uicommon, age, alive):
    ctx = load_uicommon()
    now = 1_000_000.0
    ctx.env.window_properties[10000] = {'rivulet.ui.heartbeat': 'tok|%.3f' % (now - age)}

    assert ctx.uicommon.ui_owner_alive(clock=lambda: now) is alive


def test_heartbeat_publishes_refreshes_and_clears_its_own_stamp(load_uicommon):
    ctx = load_uicommon()
    ticks = iter(range(1000, 2000))
    beat = ctx.uicommon.UiHeartbeat(interval=0.005, clock=lambda: float(next(ticks)))
    props = ctx.env.window_properties.setdefault(10000, {})

    with beat:
        first = props['rivulet.ui.heartbeat']
        assert first.startswith(beat._token + '|')
        deadline = time.time() + 5
        while props['rivulet.ui.heartbeat'] == first and time.time() < deadline:
            time.sleep(0.005)
        assert props['rivulet.ui.heartbeat'] != first  # the daemon thread refreshed it
        assert beat._thread.is_alive()

    assert 'rivulet.ui.heartbeat' not in props
    assert 'rivulet.ui.phase' not in props
    assert beat._thread is None  # joined


def test_heartbeat_stop_never_clears_a_newer_interpreters_stamp(load_uicommon):
    ctx = load_uicommon()
    beat = ctx.uicommon.UiHeartbeat(interval=60.0)
    props = ctx.env.window_properties.setdefault(10000, {})
    beat.start()
    props['rivulet.ui.heartbeat'] = 'other-token|123.000'  # a newer UI took over

    beat.stop()

    assert props['rivulet.ui.heartbeat'] == 'other-token|123.000'


def test_heartbeat_start_clears_a_phase_left_stuck_by_a_dead_session(load_uicommon):
    ctx = load_uicommon()
    ctx.uicommon.begin_player_phase()  # a killed interpreter never ended it
    beat = ctx.uicommon.UiHeartbeat(interval=60.0)
    props = ctx.env.window_properties[10000]

    with beat:
        assert props['rivulet.ui.phase'] == 'addon'
        assert ctx.uicommon.input_suppressed() is False


def test_window_property_failures_degrade_to_no_marker(load_uicommon, monkeypatch):
    ctx = load_uicommon()

    def boom(_window_id):
        raise RuntimeError('no window manager yet')

    monkeypatch.setattr(ctx.uicommon.xbmcgui, 'Window', boom)

    ctx.uicommon.begin_player_phase()  # must not raise
    ctx.uicommon.end_player_phase()
    assert ctx.uicommon.ui_owner_alive() is False
    assert ctx.uicommon.launch_action() == ctx.uicommon.LAUNCH_OPEN


@pytest.mark.parametrize('alive,phase,playing,verdict', [
    (False, 'player', True, 'open'),    # no owner at all: a genuine launch
    (False, 'addon', False, 'open'),
    (True, 'player', False, 'ignore'),  # the post-stop refresh, mid CloseFile
    (True, 'player', True, 'show'),     # user left the video and opened Rivulet (#73)
    (True, 'addon', False, 'ignore'),   # the same refresh landing just after phase 3 began
    (True, 'addon', True, 'open'),      # background playback + deliberate launch
])
def test_launch_action_matrix(load_uicommon, alive, phase, playing, verdict):
    ctx = load_uicommon()
    props = ctx.env.window_properties.setdefault(10000, {})
    props['rivulet.ui.phase'] = phase
    if alive:
        props['rivulet.ui.heartbeat'] = 'tok|%.3f' % time.time()
    ctx.env.player_is_playing = playing

    assert ctx.uicommon.launch_action() == verdict


# ---------------------------------------------------------------------------
# BaseWindow.onAction() - the shared back-navigation contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('action_id', [9, 10, 92], ids=['nav-back', 'previous-menu', 'backspace'])
def test_basewindow_onaction_back_actions_close_the_window(load_uicommon, action_id):
    ctx = load_uicommon()
    import xbmcgui
    win = ctx.uicommon.BaseWindow('Some.xml', '/addon/path', 'Default', '1080i')

    win.onAction(xbmcgui.Action(action_id))

    assert win.closed is True


def test_basewindow_onaction_non_back_action_does_not_close(load_uicommon):
    ctx = load_uicommon()
    import xbmcgui
    win = ctx.uicommon.BaseWindow('Some.xml', '/addon/path', 'Default', '1080i')

    win.onAction(xbmcgui.Action(1))  # ACTION_MOVE_LEFT-ish, not a back action

    assert win.closed is False


# ---------------------------------------------------------------------------
# escape_label()
# ---------------------------------------------------------------------------


def test_escape_label_is_re_exported_from_streaminfo(load_uicommon):
    """The pure implementation lives in `lib.stremio.streaminfo` (Kodi-
    independent - see that module's docstring) since `format_label()`/
    `format_details()` there need it too; `uicommon.escape_label` is
    just that same function re-exported so every existing call site
    keeps working unchanged. Full behavioural coverage (tag/`$INFO[...]`
    stripping, non-str input, ...) lives in tests/test_streaminfo.py."""
    from lib.stremio.streaminfo import escape_label as streaminfo_escape_label

    ctx = load_uicommon()

    assert ctx.uicommon.escape_label is streaminfo_escape_label


# ---------------------------------------------------------------------------
# fetch_and_validate_addon()
# ---------------------------------------------------------------------------


class _FakeAddonClient:
    def __init__(self, manifest=None, error=None):
        self._manifest = manifest
        self._error = error
        self.manifest_calls = []

    def manifest(self, url):
        self.manifest_calls.append(url)
        if self._error is not None:
            raise self._error
        return self._manifest


def test_fetch_and_validate_addon_returns_manifest_on_success(load_uicommon):
    ctx = load_uicommon()
    client = _FakeAddonClient(manifest={'id': 'org.stremio.cinemeta', 'name': 'Cinemeta'})

    manifest, transport_url, error_id = ctx.uicommon.fetch_and_validate_addon(
        client, 'https://example.com/manifest.json'
    )

    assert manifest == {'id': 'org.stremio.cinemeta', 'name': 'Cinemeta'}
    assert transport_url == 'https://example.com/manifest.json'
    assert error_id is None
    assert client.manifest_calls == ['https://example.com/manifest.json']


def test_fetch_and_validate_addon_rejects_invalid_transport_url(load_uicommon):
    ctx = load_uicommon()
    client = _FakeAddonClient(manifest={'id': 'x'})

    manifest, transport_url, error_id = ctx.uicommon.fetch_and_validate_addon(
        client, 'ftp://example.com/manifest.json'
    )

    assert manifest is None
    assert transport_url is None
    assert error_id == 30014
    assert client.manifest_calls == []  # never reached the network for an invalid url


def test_fetch_and_validate_addon_returns_error_when_manifest_fetch_fails(load_uicommon):
    from lib.stremio.addons import AddonError

    ctx = load_uicommon()
    client = _FakeAddonClient(error=AddonError('boom'))

    manifest, transport_url, error_id = ctx.uicommon.fetch_and_validate_addon(
        client, 'https://example.com/manifest.json'
    )

    assert manifest is None
    assert transport_url is None
    assert error_id == 30014


def test_fetch_and_validate_addon_rejects_manifest_missing_id(load_uicommon):
    ctx = load_uicommon()
    client = _FakeAddonClient(manifest={'name': 'No id here'})

    manifest, transport_url, error_id = ctx.uicommon.fetch_and_validate_addon(
        client, 'https://example.com/manifest.json'
    )

    assert manifest is None
    assert transport_url is None
    assert error_id == 30014


def test_fetch_and_validate_addon_rejects_falsy_manifest(load_uicommon):
    ctx = load_uicommon()
    client = _FakeAddonClient(manifest=None)

    manifest, transport_url, error_id = ctx.uicommon.fetch_and_validate_addon(
        client, 'https://example.com/manifest.json'
    )

    assert manifest is None
    assert transport_url is None
    assert error_id == 30014

