# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""lib.outrobinge: the credits-driven next-episode countdown. Background
work (lookup, silent prefetch) is queued by a fake `spawn` and run by the
test, so every interleaving is explicit."""
import pytest

from lib import outrobinge
from lib.skipsegments import Segment

CANDIDATE = {'id': 'tt0903747:5:15'}
TOTAL = 2700
START = 2500


def _outro(quality='exact', start=START * 1000):
    return {'outro': Segment('outro', start, 2680000, 'skipdb', quality)}


class Rig:
    def __init__(self, segments=None, prepared='ready', verdict=True, seconds=10, countdown=None):
        self.pending, self.published, self.countdowns, self.infos = [], [], [], []
        self.playing = True
        self.prepared = prepared
        self.verdict = verdict
        self.stops = []                     # should_stop() as seen by each prepare call
        self.segments = _outro() if segments is None else segments

        def prepare(candidate, should_stop):
            self.stops.append(should_stop)
            return self.prepared

        def default_countdown(label, secs, should_stop):
            self.countdowns.append((label, secs, should_stop))
            return self.verdict

        self.binge = outrobinge.OutroBinge(
            ('tt0903747', 5, 14), CANDIDATE, seconds, prepare, countdown or default_countdown, 'S05E15',
            self.published.append, lookup=lambda *a: self.segments, spawn=self.pending.append,
            info=self.infos.append)

    def run_pending(self):
        while self.pending:
            self.pending.pop(0)()

    def tick(self, position, total=TOTAL):
        return self.binge.tick(position, total, still_playing=lambda: self.playing)

    def ready(self):
        """Lookup answered, fetch finished, armed, before the credits."""
        self.tick(100)
        self.run_pending()
        self.tick(101)      # plan: spawns the fetch
        self.run_pending()
        self.tick(102)      # arms


def test_happy_path_prefetches_silently_arms_then_counts_down_at_the_credits():
    rig = Rig()
    assert rig.tick(100) is None and len(rig.pending) == 1          # lookup spawned, nothing blocks
    rig.run_pending()
    assert rig.tick(101) is None and len(rig.pending) == 1          # plan: fetch spawned
    assert rig.published == [{'outro_start_ms': START * 1000}]
    rig.run_pending()
    assert rig.countdowns == []
    assert rig.tick(102) is None
    assert rig.published[-1] == {'outro_countdown': True}
    assert rig.tick(START - 1) is None and rig.countdowns == []
    assert rig.tick(START) == outrobinge.HANDOFF
    assert rig.countdowns[0][:2] == ('S05E15', 10)
    assert rig.binge.confirmed and rig.binge.prepared == 'ready'
    assert rig.tick(START + 1) is None and len(rig.countdowns) == 1


def test_only_a_trusted_outro_is_published_for_the_watched_rule():
    rig = Rig(segments=_outro('unverified'))
    rig.ready()
    assert {'outro_start_ms': START * 1000} not in rig.published
    assert rig.published == [{'outro_countdown': True}]      # but it still drives the countdown


def test_nothing_ready_at_the_credits_falls_back_to_the_end_of_file_behaviour():
    rig = Rig()
    rig.tick(100)
    rig.run_pending()
    rig.tick(101)                       # fetch spawned but not run yet
    assert rig.tick(START) is None and rig.countdowns == []
    rig.run_pending()                   # too late: ignored
    assert rig.tick(START + 5) is None and rig.countdowns == []
    assert {'outro_countdown': True} not in rig.published


def test_nothing_playable_for_the_next_episode_never_arms():
    rig = Rig(prepared=None)
    rig.ready()
    assert rig.tick(START) is None and rig.countdowns == []
    assert not any('outro_countdown' in fields for fields in rig.published)


@pytest.mark.parametrize('segments,total', [
    ({}, TOTAL),
    ({'intro': Segment('intro', 1000, 90000, 'skipdb', 'exact')}, TOTAL),
    (_outro(), 2510),                   # the countdown would not fit before the end
])
def test_no_usable_or_fitting_outro_starts_no_fetch(segments, total):
    rig = Rig(segments=segments)
    rig.tick(100, total)
    rig.run_pending()
    rig.tick(101, total)
    assert rig.pending == [] and rig.stops == [] and rig.published == []
    assert rig.tick(START, total) is None and rig.countdowns == []


def test_a_lookup_answer_arriving_after_the_credits_started_changes_nothing():
    rig = Rig()
    rig.tick(START + 20)
    rig.run_pending()
    assert rig.tick(START + 21) is None and rig.pending == [] and rig.countdowns == []


def test_back_on_the_countdown_keeps_playing_and_gives_the_button_back():
    rig = Rig(verdict=None)
    rig.ready()
    assert rig.tick(START) is None
    assert rig.published[-1] == {'outro_countdown': False}
    assert rig.binge.prepared is None and not rig.binge.confirmed
    assert rig.tick(START + 5) is None and len(rig.countdowns) == 1


def test_abort_is_reported():
    rig = Rig(verdict=False)
    rig.ready()
    assert rig.tick(START) == outrobinge.ABORT


def test_a_stop_during_the_countdown_is_not_a_hand_off():
    def countdown(label, secs, should_stop):
        rig.playing = False                 # the viewer pressed Stop while it ran
        assert should_stop() is True        # the dialog sees it and gives up ...
        return True                         # ... but even a True result must not hand off

    rig = Rig(countdown=countdown)
    rig.ready()
    assert rig.tick(START) is None
    assert not rig.binge.confirmed and rig.binge.outcome == outrobinge.INTERRUPTED


def test_a_stop_before_the_credits_cancels_the_prefetch_and_discards_its_result():
    rig = Rig()
    rig.tick(100)
    rig.run_pending()
    rig.tick(101)                           # fetch spawned
    rig.playing = False
    assert rig.tick(102) is None            # the stop: prefetch told to stop
    rig.run_pending()                       # ... and it finishes anyway
    assert rig.stops[0]() is True
    rig.playing = True
    assert rig.tick(START) is None and rig.countdowns == []
    assert rig.binge.prepared is None


def test_close_cancels_the_prefetch():
    rig = Rig()
    rig.tick(100)
    rig.run_pending()
    rig.tick(101)
    rig.binge.close()
    rig.run_pending()
    assert rig.stops[0]() is True and rig.binge.prepared is None


def test_the_lookup_is_given_the_duration_and_waits_for_a_slow_answer():
    calls = []
    pending = []
    binge = outrobinge.OutroBinge(('tt1', 1, 1), CANDIDATE, 10, lambda c, s: 'r', lambda *a: True, 'x',
                                  lambda fields: None, lookup=lambda *a: calls.append(a) or _outro(),
                                  spawn=pending.append)
    assert binge.tick(100, 2700) is None and binge.tick(101, 2700) is None and calls == []
    pending.pop()()
    assert calls == [('tt1', 1, 1, 2700)]


def test_failures_in_the_lookup_the_fetch_and_the_publisher_are_swallowed():
    def boom(*_a):
        raise RuntimeError('x')

    for kwargs in ({'lookup': boom}, {'prepare': boom}, {'publish': boom}):
        pending = []
        binge = outrobinge.OutroBinge(
            ('tt1', 1, 1), CANDIDATE, 10, kwargs.get('prepare', lambda c, s: 'r'), lambda *a: True, 'x',
            kwargs.get('publish', lambda fields: None), lookup=kwargs.get('lookup', lambda *a: _outro()),
            spawn=pending.append)
        for position in (100, 101, 102, START, START + 1):
            while pending:
                pending.pop(0)()
            assert binge.tick(position, 2700) in (None, outrobinge.HANDOFF)


def test_close_withdraws_a_standing_countdown_promise():
    rig = Rig()
    rig.ready()                                 # armed: the service hides its button
    rig.binge.close()
    assert rig.published[-1] == {'outro_countdown': False}
    n = len(rig.published)
    rig.binge.close()
    assert len(rig.published) == n              # once only


def test_close_without_a_promise_publishes_nothing():
    rig = Rig()
    rig.tick(100)
    rig.binge.close()
    assert rig.published == []


def test_close_after_a_hand_off_does_not_republish():
    rig = Rig()
    rig.ready()
    assert rig.tick(START) == outrobinge.HANDOFF
    n = len(rig.published)
    rig.binge.close()
    assert len(rig.published) == n


def test_a_countdown_cut_by_the_end_of_the_file_is_interrupted_not_declined():
    def countdown(label, secs, should_stop):
        rig.playing = False
        return None

    rig = Rig(countdown=countdown)
    rig.ready()
    assert rig.tick(START) is None
    assert rig.binge.outcome == outrobinge.INTERRUPTED and rig.binge.prepared == 'ready'


def test_back_is_a_declined_outcome():
    rig = Rig(verdict=None)
    rig.ready()
    rig.tick(START)
    assert rig.binge.outcome == outrobinge.DECLINED and rig.binge.prepared is None


def _infos(rig, key):
    return [line for line in rig.infos if key in line]


def test_the_steps_to_a_hand_off_are_each_logged_once():
    rig = Rig()
    rig.ready()
    assert rig.tick(START) == outrobinge.HANDOFF
    rig.tick(START + 1)
    for key in ('prefetch: started', 'prefetch: finished', 'armed', 'countdown: started', 'handed off'):
        assert len(_infos(rig, key)) == 1, key
    assert '2500.0' in _infos(rig, 'armed')[0]


def test_declined_countdown_and_the_fallback_reasons_are_logged():
    rig = Rig(verdict=None)
    rig.ready()
    rig.tick(START)
    assert len(_infos(rig, 'declined')) == 1
    late = Rig()
    late.tick(100)
    late.run_pending()
    late.tick(101)
    late.tick(START)
    assert len(_infos(late, 'none (next episode not ready')) == 1
    unfit = Rig(segments=_outro())
    unfit.tick(100, 2510)
    unfit.run_pending()
    unfit.tick(101, 2510)
    assert len(_infos(unfit, 'does not fit')) == 1


def test_a_cancelled_prefetch_is_logged():
    rig = Rig()
    rig.tick(100)
    rig.run_pending()
    rig.tick(101)
    rig.binge.close()
    rig.run_pending()
    assert len(_infos(rig, 'prefetch: cancelled')) == 1
