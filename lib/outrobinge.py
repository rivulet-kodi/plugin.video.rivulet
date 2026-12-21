# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Start the next-episode countdown when the credits start, not when the
file ends (pure Python, no ``xbmc*`` imports; the lookup, the stream
preparation, the countdown dialog and the context publishing are injected).

Without a known outro, binge-watching is unchanged: the countdown opens
after the episode has played through (`streamswindow._try_binge_watch`).
With one, `OutroBinge.tick()` - called from the playback wait with the
position - opens it over the playing video once the position reaches the
credits' start and, if the viewer lets it run out (or presses OK, "play
now"), tells the wait to stop the player and move on to the next episode.
Backing out of the countdown leaves the video playing and the usual
countdown after its natural end exactly as before. A viewer who stops the
video, during the countdown or while the next episode is still being
prepared, gets no next episode: a stop is a stop.

The next episode's streams are fetched silently (no spinner over the
video) on a background thread as soon as the credits' start is known,
well before they begin. The countdown only ever consumes a finished
result: when the fetch is not done by the credits' start, or found nothing
playable, nothing happens and the old end-of-file countdown applies.

The service must know two things the plugin process learns, through
`publish(fields)` (they land in the now-playing context, which is replaced
wholesale for the next video, so they cannot leak across playbacks):

* ``outro_start_ms``: the credits' start, only when trusted
  (`skipsegments.trusted_outro_start_ms`): what marks the episode watched.
* ``outro_countdown``: True once a countdown is certain to run (the
  streams are ready before the credits start), False when it was
  declined; the service shows its "Skip credits" button unless this is
  True.

The lookup is this process' own (`lib.stremio.skipproviders.lookup`): the
add-on's plugin process and the background service are separate Python
interpreters and share no memory, and one request pair of ~0.1 s per
episode is cheaper than a hand-off through disk.
"""
import threading

from lib import skipsegments
from lib.stremio import skipproviders

#: What `tick()` asks of the playback wait.
HANDOFF = 'handoff'
ABORT = 'abort'

#: `OutroBinge.outcome` values.
DECLINED = 'declined'
INTERRUPTED = 'interrupted'

#: The countdown must fit between the credits' start and the end of the
#: file with this much to spare; a shorter outro keeps the old behaviour.
FIT_MARGIN_S = 2


def _spawn_thread(target):
    threading.Thread(target=target, name='rivulet-outro-lookup', daemon=True).start()


class OutroBinge:
    def __init__(self, identity, candidate, countdown_seconds, prepare, countdown, label, publish,
                 lookup=skipproviders.lookup, spawn=_spawn_thread, log=None, info=None):
        """`identity` is `lib.skipsegments.identity_from_context`'s tuple for
        the episode being played, `candidate` the next episode (a Stremio
        video dict). `prepare(candidate, should_stop)` fetches silently
        whatever the chain needs to play it (None when it cannot);
        `countdown(label, seconds, should_stop)` is
        `streamswindow._binge_countdown`'s True/None/False contract (None
        when `should_stop()` fires); `label` names the candidate in it;
        `publish(fields)` merges fields into the now-playing context.
        `log(message)` takes failures, `info(message)` the one-line account
        of each step the countdown took (never per tick)."""
        self.identity = identity
        self.candidate = candidate
        #: What `prepare` returned; kept only while a hand-off may use it.
        self.prepared = None
        #: True once the viewer let the countdown run out (or skipped it).
        self.confirmed = False
        #: How a countdown that was shown ended without a hand-off:
        #: `DECLINED` (Back) or `INTERRUPTED` (the file ended or the viewer
        #: stopped while it ran; the wait tells the two apart afterwards).
        self.outcome = None
        self._seconds = countdown_seconds
        self._prepare = prepare
        self._countdown = countdown
        self._label = label
        self._publish = publish
        self._lookup = lookup
        self._spawn = spawn
        self._log = log or (lambda message: None)
        self._info = info or (lambda message: None)
        self._cancel = threading.Event()
        self._started = False
        self._segments = None
        self._start_ms = None
        self._fetched = False
        self._armed = False
        self._finished = False

    def close(self):
        """Playback is over: abandon any fetch still running and withdraw a
        countdown promise still standing (an early exit such as a show
        request), so the service's "Skip credits" button is not suppressed
        for a countdown that will never run."""
        self._cancel.set()
        if self._armed:
            self._armed = False
            self._publish({'outro_countdown': False})

    def tick(self, position_s, total_s, still_playing=lambda: True):
        """One playback sample (seconds). Returns `HANDOFF` when the
        countdown was confirmed (the wait stops the player), `ABORT` when
        Kodi is shutting down, else None. `still_playing()` says whether
        the player still plays (False after a user stop)."""
        if self._finished:
            return None
        if not still_playing():
            self._finish()
            return None
        try:
            return self._step(position_s, total_s, still_playing)
        except Exception as exc:  # noqa: BLE001 - the outro countdown is a convenience; any failure keeps the old behaviour
            self._log('outro countdown failed: %r' % (exc,))
            self._finish()
            return None

    def _finish(self, keep_prepared=False):
        """No (further) countdown for this playback; withdraws a promise
        already published so the service's button is not suppressed."""
        self._finished = True
        if not keep_prepared:
            self.prepared = None
        self._cancel.set()
        if self._armed:
            self._armed = False
            self._publish({'outro_countdown': False})

    def _step(self, position_s, total_s, still_playing):
        if not self._started:
            self._started = True
            self._spawn(lambda: self._look_up(int(total_s)))
            return None
        if self._segments is None:
            return None
        if self._start_ms is None:
            return self._plan(position_s, total_s)
        if position_s * 1000 < self._start_ms:
            self._arm_when_ready()
            return None
        # At or past the credits' start.
        if not self._armed or total_s - position_s < self._seconds + FIT_MARGIN_S:
            self._fall_back('next episode not ready in time' if not self._armed
                            else 'countdown does not fit before the end')
            self._finish()
            return None
        return self._run_countdown(still_playing)

    def _plan(self, position_s, total_s):
        """The lookup answered: decide whether a countdown is possible and
        start fetching the next episode."""
        start_ms = skipsegments.outro_start_ms(self._segments)
        reason = None
        if start_ms is None:
            reason = 'no outro known'
        elif position_s * 1000 >= start_ms:
            reason = 'lookup answered after the credits started'
        elif total_s - start_ms / 1000.0 < self._seconds + FIT_MARGIN_S:
            reason = 'countdown does not fit between the outro start and the end'
        if reason is not None:
            self._fall_back(reason)
            self._finish()
            return None
        self._start_ms = start_ms
        trusted = skipsegments.trusted_outro_start_ms(self._segments)
        if trusted is not None:
            self._publish({'outro_start_ms': trusted})
        self._info('outro countdown: outro starts at %.1fs, prefetching %s' % (start_ms / 1000.0, self._label))
        self._spawn(self._fetch)
        return None

    def _fall_back(self, reason):
        self._info('outro countdown: none (%s), the end-of-file countdown applies' % reason)

    def _arm_when_ready(self):
        """Promise the countdown to the service once the streams are in,
        which is only ever before the credits start."""
        if self._armed or not self._fetched:
            return
        if self.prepared is None:
            self._fall_back('next episode has no playable stream')
            self._finish()
            return
        self._armed = True
        self._info('outro countdown: armed (outro start %.1fs, %s ready)' % (self._start_ms / 1000.0, self._label))
        self._publish({'outro_countdown': True})

    def _run_countdown(self, still_playing):
        self._finished = True
        self._info('outro countdown: started (%ds) for %s' % (self._seconds, self._label))
        verdict = self._countdown(self._label, self._seconds, lambda: not still_playing())
        if verdict is False:
            self._info('outro countdown: aborted, Kodi is shutting down')
            return ABORT
        if verdict is True and still_playing():
            self._info('outro countdown: handed off to %s' % self._label)
            self.confirmed = True
            self._armed = False     # playback ends now; nothing left to withdraw
            return HANDOFF
        interrupted = not still_playing()
        self.outcome = INTERRUPTED if interrupted else DECLINED
        if not interrupted:
            self._info('outro countdown: declined with Back, playback continues')
        self._finish(keep_prepared=interrupted)
        return None

    def _fetch(self):
        self._info('outro prefetch: started')
        try:
            self.prepared = self._prepare(self.candidate, self._cancel.is_set)
        except Exception as exc:  # noqa: BLE001 - a fetch must never raise out of its thread
            self._log('outro prefetch failed: %r' % (exc,))
            self.prepared = None
        if self._cancel.is_set():
            self._info('outro prefetch: cancelled')
            self.prepared = None
        else:
            self._info('outro prefetch: finished, %s' % ('ready' if self.prepared is not None else 'nothing playable'))
        self._fetched = True

    def _look_up(self, duration_s):
        try:
            self._segments = self._lookup(*self.identity, duration_s)
        except Exception as exc:  # noqa: BLE001 - a lookup must never raise out of its thread
            self._log('outro lookup failed: %r' % (exc,))
            self._segments = {}
