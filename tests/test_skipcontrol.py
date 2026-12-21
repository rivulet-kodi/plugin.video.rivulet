# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""lib.skipcontrol's state machine (button, auto-skip, once per segment,
credits rules), the SkipOverlay window, and lib.outrobinge's countdown
trigger. The lookup runs synchronously via `spawn=lambda f: f()`."""
import contextlib

import pytest

from lib import skipcontrol as sc
from lib.skipsegments import Segment
from lib.stremio.skipproviders import Segments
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
        self.toasts, self.seeks, self.logs, self.lookups, self.infos = [], [], [], [], []
        self._segments = SEGMENTS if segments is None else segments

        def lookup(*args):
            self.lookups.append(args)
            answer = Segments(self._segments)
            answer.report = getattr(self._segments, 'report', '')
            return answer

        self.ctl = sc.SkipController(
            lambda key, default: self.settings.get(key, default), self.overlay,
            self.toasts.append, self.logs.append, lookup=lookup, spawn=lambda target: target(),
            info=self.infos.append)
        self.ctl.begin(context, 2700)

    def tick(self, seconds, armed=False, fullscreen=True):
        self.ctl.tick(seconds, self.seeks.append, armed, fullscreen)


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


def test_credits_belong_to_the_countdown_only_while_the_addon_promises_one():
    h = Harness()
    h.tick(2510, armed=True)
    assert h.overlay.labels == []
    # The promise is withdrawn (countdown declined / did not fit): the button appears.
    h.tick(2511, armed=False)
    assert h.overlay.labels == [30683]


def test_credits_button_when_no_countdown_was_ever_promised():
    h = Harness()  # a next episode exists, but the add-on never armed a countdown
    h.tick(2510)
    assert h.overlay.labels == [30683]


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


def test_button_only_shows_over_fullscreen_video_and_returns_with_it():
    h = Harness()
    h.tick(61, fullscreen=False)
    assert h.overlay.labels == [] and not h.overlay.open
    h.tick(62)
    assert h.overlay.labels == [30681] and h.overlay.open
    h.tick(63, fullscreen=False)
    assert not h.overlay.open
    h.tick(64)
    assert h.overlay.labels == [30681, 30681] and h.overlay.open
    assert h.seeks == []


def test_leaving_fullscreen_does_not_stop_auto_skip():
    h = Harness(settings={'skip_segments_auto': True})
    h.tick(61, fullscreen=False)
    assert h.seeks == [120.0]


def test_only_a_trusted_outro_drives_the_watched_rule():
    from lib.skipsegments import Segment
    for quality, expected in (('exact', 2500000), ('shifted', 2500000), ('corroborated', None),
                              ('agnostic', None), ('unverified', None)):
        outro = Segment('outro', 2500000, 2680000, 'skipdb', quality)
        assert Harness(segments={'outro': outro}).ctl.outro_start_ms() == expected


def test_the_lookup_is_summarised_once_with_what_was_kept_and_why_not():
    answer = Segments(SEGMENTS)
    answer.report = 'skipdb ok, introdb timeout; dropped: intro introdb (disagrees with skipdb)'
    h = Harness(segments=answer)
    h.ctl.end()
    lines = [line for line in h.infos if line.startswith('skip: tt0903747 S5E14')]
    assert len(lines) == 1
    assert 'duration 2700s' in lines[0] and 'skipdb/exact' in lines[0]
    assert 'introdb timeout' in lines[0] and 'dropped: intro introdb' in lines[0]


def test_button_press_dismissal_and_auto_skip_are_each_logged_once():
    h = Harness()
    h.tick(61)
    h.tick(65)
    assert len([line for line in h.infos if 'intro button shown' in line]) == 1
    h.overlay.press = True
    h.tick(66)
    assert len([line for line in h.infos if 'button pressed' in line and '66.0s -> 120.0s' in line]) == 1
    h = Harness()
    h.tick(61)
    h.overlay.back = True
    h.tick(62)
    assert len([line for line in h.infos if 'dismissed' in line]) == 1
    h = Harness(settings={'skip_segments_auto': True})
    h.tick(61)
    h.tick(70)
    assert len([line for line in h.infos if 'auto-skipped' in line and '61.0s -> 120.0s' in line]) == 1
