# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""lib.skipcontrol's state machine (button, auto-skip, once per segment,
credits rules), the SkipOverlay window, and lib.outrobinge's countdown
trigger. The lookup runs synchronously via `spawn=lambda f: f()`."""
import contextlib

import pytest

from lib import outrobinge
from lib import skipcontrol as sc
from lib.skipsegments import Segment
from tests.kodistubs import install_kodi_stubs

DUR_MS = 2700000


def _s(kind, start, end):
    return Segment(kind, start, end, 'skipdb', 'exact')


SEGMENTS = {
    'intro': _s('intro', 60000, 120000),
    'recap': _s('recap', 10000, 40000),
    'outro': _s('outro', 2500000, 2680000),
}
SERIES = {'type': 'series', 'id': 'tt0903747', 'video_id': 'tt0903747:5:14', 'next_video_id': 'tt0903747:5:15'}
LAST = {'type': 'series', 'id': 'tt0903747', 'video_id': 'tt0903747:5:16'}
MOVIE = {'type': 'movie', 'id': 'tt0371746', 'video_id': None}


class FakeOverlay:
    def __init__(self):
        self.labels = []
        self.hides = 0
        self.open = False
        self.press = False
        self.back = False
        self.fail = False

    def show(self, label_id):
        if self.fail:
            raise RuntimeError('no window')
        self.open = True
        self.labels.append(label_id)

    def hide(self):
        self.hides += 1
        self.open = False

    def take_press(self):
        pressed, self.press = self.press, False
        return pressed

    def take_dismiss(self):
        back, self.back = self.back, False
        return back


class Harness:
    def __init__(self, segments=None, settings=None, context=SERIES):
        self.overlay = FakeOverlay()
        self.settings = {'skip_segments_enable': True, 'skip_segments_auto': False,
                         'skip_segments_outro': True, 'binge_enable': True}
        self.settings.update(settings or {})
        self.toasts, self.seeks, self.logs, self.lookups = [], [], [], []
        self._segments = SEGMENTS if segments is None else segments

        def lookup(*args):
            self.lookups.append(args)
            return dict(self._segments)

        self.ctl = sc.SkipController(
            lambda key, default: self.settings.get(key, default), self.overlay,
            self.toasts.append, self.logs.append, lookup=lookup, spawn=lambda target: target())
        self.ctl.begin(context, 2700)

    def tick(self, seconds):
        self.ctl.tick(seconds, self.seeks.append)


def test_begin_looks_up_identity_and_duration():
    h = Harness()
    assert h.lookups == [('tt0903747', 5, 14, 2700)]
    assert h.ctl.active()


def test_disabled_or_unidentifiable_playbacks_do_nothing():
    assert Harness(settings={'skip_segments_enable': False}).lookups == []
    assert Harness(context={'type': 'movie', 'id': 'bad'}).lookups == []
    assert not Harness(context={'live': True, 'type': 'movie', 'id': 'tt1234567'}).ctl.active()


def test_button_shows_inside_a_segment_and_hides_after_it():
    h = Harness()
    h.tick(45)
    assert h.overlay.labels == [] and not h.overlay.open
    h.tick(61)
    assert h.overlay.labels == [30681] and h.overlay.open
    h.tick(70)
    assert h.overlay.labels == [30681]  # not re-shown every tick
    h.tick(121)
    assert not h.overlay.open and h.seeks == []


def test_recap_label():
    h = Harness()
    h.tick(11)
    assert h.overlay.labels == [30682]


def test_press_seeks_to_segment_end_and_is_not_offered_again():
    h = Harness()
    h.tick(61)
    h.overlay.press = True
    h.tick(62)
    assert h.seeks == [120.0] and not h.overlay.open
    h.tick(65)  # the user seeks back into it
    assert not h.overlay.open and h.seeks == [120.0]


def test_back_dismisses_for_the_rest_of_the_playback():
    h = Harness()
    h.tick(61)
    h.overlay.back = True
    h.tick(62)
    assert not h.overlay.open
    h.tick(63)
    assert h.overlay.labels == [30681] and h.seeks == []


def test_auto_skip_seeks_once_with_a_toast_and_never_again():
    h = Harness(settings={'skip_segments_auto': True})
    h.tick(61)
    assert h.seeks == [120.0] and h.toasts == [30685] and h.overlay.labels == []
    h.tick(70)  # seeked back in
    assert h.seeks == [120.0] and h.toasts == [30685]
    h.tick(11)
    assert h.seeks == [120.0, 40.0] and h.toasts == [30685, 30686]


def test_failed_auto_seek_is_logged_without_a_toast():
    h = Harness(settings={'skip_segments_auto': True})

    def bad_seek(_):
        raise RuntimeError('seek failed')

    h.ctl.tick(61, bad_seek)
    assert h.toasts == [] and h.logs


def test_credits_belong_to_the_countdown_when_a_next_episode_exists():
    h = Harness()
    h.tick(2510)
    assert h.overlay.labels == []


@pytest.mark.parametrize('context,settings', [
    (LAST, {}),
    (MOVIE, {}),
    (SERIES, {'skip_segments_outro': False}),
    (SERIES, {'binge_enable': False}),
])
def test_credits_button_without_a_countdown(context, settings):
    h = Harness(context=context, settings=settings)
    h.tick(2510)
    assert h.overlay.labels == [30683]
    h.overlay.press = True
    h.tick(2511)
    assert h.seeks == [2680.0]


def test_credits_are_never_auto_skipped():
    h = Harness(context=LAST, settings={'skip_segments_auto': True})
    h.tick(2510)
    assert h.seeks == [] and h.overlay.labels == [30683]


def test_post_credits_scene_retargets_the_credits_button_and_is_never_skipped():
    segments = dict(SEGMENTS, outro=_s('outro', 2500000, 2640000), post_credits=_s('post_credits', 2640000, 2700000))
    h = Harness(segments=segments, context=MOVIE, settings={'skip_segments_auto': True})
    h.tick(2510)
    assert h.overlay.labels == [30684]
    h.overlay.press = True
    h.tick(2511)
    assert h.seeks == [2640.0]
    h.tick(2650)  # inside the scene: nothing offered
    assert h.seeks == [2640.0]


def test_end_closes_everything_and_forgets_the_playback():
    h = Harness()
    h.tick(61)
    h.ctl.end()
    assert not h.overlay.open and not h.ctl.active()
    h.tick(62)
    assert h.overlay.labels == [30681]


def test_hide_overlay_keeps_the_segments_for_the_final_push():
    h = Harness()
    h.tick(61)
    h.ctl.hide_overlay()
    assert not h.overlay.open and h.ctl.outro_start_ms() == 2500000


def test_new_playback_never_inherits_the_previous_overlay():
    h = Harness()
    h.tick(61)
    h.ctl.begin(SERIES, 2700)
    assert not h.overlay.open


def test_outro_start_follows_the_setting():
    h = Harness(settings={'skip_segments_outro': False})
    assert h.ctl.outro_start_ms() is None
    assert Harness().ctl.outro_start_ms() == 2500000


def test_overlay_failures_are_given_up_on_not_retried():
    h = Harness()
    h.overlay.fail = True
    h.tick(61)
    h.overlay.fail = False
    h.tick(62)
    assert h.overlay.labels == [] and h.logs


def test_lookup_failure_leaves_no_segments_and_never_raises():
    overlay = FakeOverlay()

    def lookup(*_):
        raise RuntimeError('boom')

    ctl = sc.SkipController(lambda k, d: d, overlay, lambda s: None, lambda m: None,
                            lookup=lookup, spawn=lambda target: target())
    ctl.begin(SERIES, 100)
    ctl.tick(61, lambda s: None)
    assert ctl.segments() == {} and not overlay.open


def test_segments_not_yet_arrived_do_nothing_and_do_not_poll_fast():
    overlay = FakeOverlay()
    ctl = sc.SkipController(lambda k, d: d, overlay, lambda s: None, lambda m: None,
                            lookup=lambda *a: {}, spawn=lambda target: None)
    ctl.begin(SERIES, 100)
    ctl.tick(61, lambda s: None)
    assert not overlay.open and not ctl.wants_fast_poll()


def test_fast_poll_only_near_a_segment():
    h = Harness()
    h.tick(10)
    assert h.ctl.wants_fast_poll()          # inside the recap
    h.tick(30)
    h.tick(45)
    assert not h.ctl.wants_fast_poll()      # recap behind, intro 15 s away
    h.tick(57)
    assert h.ctl.wants_fast_poll()          # intro within APPROACH_MS
    h.tick(61)
    assert h.ctl.wants_fast_poll()          # button up


@pytest.mark.parametrize('position', [None, 'x', float('nan'), float('inf')])
def test_garbage_positions_are_ignored(position):
    h = Harness()
    h.ctl.tick(position, h.seeks.append)
    assert h.seeks == [] and not h.overlay.open


# -- SkipOverlay with the Kodi stubs ----------------------------------------------


@pytest.fixture
def overlay_env():
    with contextlib.ExitStack() as stack:
        ctx = stack.enter_context(install_kodi_stubs(reload=('lib.ui.skipoverlay',)))
        import xbmcaddon
        yield ctx, ctx.skipoverlay.SkipOverlay(xbmcaddon.Addon())


def test_overlay_shows_non_modally_with_a_localized_label(overlay_env):
    ctx, overlay = overlay_env
    overlay.show(30681)
    window = overlay._window
    assert window.shown and window.modal_calls == 0
    assert window.getControl(30400).label == 'STR30681'
    assert window.getFocusId() == 30400
    overlay.show(30683)  # relabel, same window
    assert overlay._window is window and window.getControl(30400).label == 'STR30683'


def test_overlay_click_and_back_are_taken_once(overlay_env):
    ctx, overlay = overlay_env
    import xbmcgui
    overlay.show(30681)
    assert not overlay.take_press() and not overlay.take_dismiss()
    overlay._window.onClick(30400)
    overlay._window.onClick(99999)
    assert overlay.take_press() and not overlay.take_press()
    overlay._window.onAction(xbmcgui.Action(92))
    assert overlay.take_dismiss() and not overlay.take_dismiss()


def test_overlay_forwards_arrows_as_player_steps_and_ignores_the_rest(overlay_env):
    ctx, overlay = overlay_env
    import xbmcgui
    overlay.show(30681)
    for action_id in (1, 2, 3, 4, 7):
        overlay._window.onAction(xbmcgui.Action(action_id))
    assert ctx.env.executed_builtins == [
        'Action(StepBack)', 'Action(StepForward)', 'Action(BigStepForward)', 'Action(BigStepBack)']


def test_overlay_hide_closes_and_is_idempotent(overlay_env):
    _ctx, overlay = overlay_env
    overlay.hide()
    overlay.show(30681)
    window = overlay._window
    overlay.hide()
    overlay.hide()
    assert window.closed and overlay._window is None
    assert not overlay.take_press()


# -- OutroBinge ---------------------------------------------------------------------

CANDIDATE = {'id': 'tt0903747:5:15'}


class OutroHarness:
    def __init__(self, segments=None, verdict=True, prepared='ready', seconds=10):
        self.countdowns, self.prepares = [], []
        self.verdict = verdict
        self.prepared = prepared
        segments = {'outro': _s('outro', 2500000, 2680000)} if segments is None else segments
        self.lookups = []

        def lookup(*args):
            self.lookups.append(args)
            return segments

        def prepare(candidate):
            self.prepares.append(candidate)
            return self.prepared

        def countdown(label, secs):
            self.countdowns.append((label, secs))
            return self.verdict

        self.binge = outrobinge.OutroBinge(
            ('tt0903747', 5, 14), CANDIDATE, seconds, prepare, countdown, 'S05E15',
            lookup=lookup, spawn=lambda target: target())


def test_outro_countdown_opens_at_the_credits_and_hands_off_when_confirmed():
    h = OutroHarness()
    assert h.binge.tick(100, 2700) is None           # first tick starts the lookup, with the duration
    assert h.lookups == [('tt0903747', 5, 14, 2700)]
    assert h.binge.tick(2499, 2700) is None and h.countdowns == []
    assert h.binge.tick(2500, 2700) == outrobinge.HANDOFF
    assert h.countdowns == [('S05E15', 10)] and h.binge.confirmed and h.binge.prepared == 'ready'
    assert h.binge.tick(2501, 2700) is None and len(h.countdowns) == 1  # once only


def test_outro_countdown_back_keeps_playing_and_never_reopens():
    h = OutroHarness(verdict=None)
    h.binge.tick(100, 2700)
    assert h.binge.tick(2500, 2700) is None and not h.binge.confirmed
    assert h.binge.tick(2600, 2700) is None and len(h.countdowns) == 1


def test_outro_countdown_abort_is_reported():
    h = OutroHarness(verdict=False)
    h.binge.tick(100, 2700)
    assert h.binge.tick(2500, 2700) == outrobinge.ABORT


@pytest.mark.parametrize('segments,total', [
    ({}, 2700),
    ({'intro': _s('intro', 1000, 90000)}, 2700),
    ({'outro': _s('outro', 2500000, 2680000)}, 2510),   # countdown would not fit before the end
])
def test_no_usable_outro_changes_nothing(segments, total):
    h = OutroHarness(segments=segments)
    h.binge.tick(1, total)
    assert h.binge.tick(2600, total) is None and h.countdowns == [] and h.prepares == []


def test_unprepared_next_episode_changes_nothing():
    h = OutroHarness(prepared=None)
    h.binge.tick(1, 2700)
    assert h.binge.tick(2600, 2700) is None and h.countdowns == []


def test_outro_waits_for_a_slow_lookup():
    pending = []
    binge = outrobinge.OutroBinge(('tt1', 1, 1), CANDIDATE, 10, lambda c: 'r', lambda label, secs: True, 'x',
                                  lookup=lambda *a: {'outro': _s('outro', 2500000, 2680000)},
                                  spawn=pending.append)
    assert binge.tick(2600, 2700) is None and binge.tick(2601, 2700) is None
    pending.pop()()
    assert binge.tick(2602, 2700) == outrobinge.HANDOFF


def test_outro_failures_are_swallowed():
    def boom(candidate):
        raise RuntimeError('x')

    binge = outrobinge.OutroBinge(('tt1', 1, 1), CANDIDATE, 10, boom, lambda label, secs: True, 'x',
                                  lookup=lambda *a: {'outro': _s('outro', 2500000, 2680000)},
                                  spawn=lambda t: t())
    binge.tick(1, 2700)
    assert binge.tick(2600, 2700) is None and binge.tick(2601, 2700) is None
