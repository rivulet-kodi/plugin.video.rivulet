# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Start the next-episode countdown when the credits start, not when the
file ends (pure Python, no ``xbmc*`` imports; the lookup, the stream
preparation and the countdown dialog are injected).

Without a known outro, binge-watching is unchanged: the countdown opens
after the episode has played through (`streamswindow._try_binge_watch`).
With one, `OutroBinge.tick()` - called from the playback wait with the
position - opens it over the playing video once the position reaches the
credits' start and, if the viewer lets it run out (or presses OK, "play
now"), tells the wait to stop the player and move on to the next episode.
Backing out of the countdown leaves the video playing and the usual
countdown after its natural end exactly as before.

Everything that could make this worse than not having it falls back to the
old behaviour: no segment lookup answer, no valid outro, credits too close
to the end for the countdown to fit, a next episode whose streams cannot
be prepared.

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

#: The countdown must fit between the credits' start and the end of the
#: file with this much to spare; a shorter outro keeps the old behaviour.
FIT_MARGIN_S = 2


def _spawn_thread(target):
    threading.Thread(target=target, name='rivulet-outro-lookup', daemon=True).start()


class OutroBinge:
    def __init__(self, identity, candidate, countdown_seconds, prepare, countdown, label,
                 lookup=skipproviders.lookup, spawn=_spawn_thread, log=None):
        """`identity` is `lib.skipsegments.identity_from_context`'s tuple for
        the episode being played, `candidate` the next episode (a Stremio
        video dict). `prepare(candidate)` returns whatever the chain needs
        to play it (None when it cannot); `countdown(label, seconds)` is
        `streamswindow._binge_countdown`'s True/None/False contract; `label`
        names the candidate in it."""
        self.identity = identity
        self.candidate = candidate
        #: What `prepare` returned; set once the countdown was confirmed.
        self.prepared = None
        #: True once the viewer let the countdown run out (or skipped it).
        self.confirmed = False
        self._seconds = countdown_seconds
        self._prepare = prepare
        self._countdown = countdown
        self._label = label
        self._lookup = lookup
        self._spawn = spawn
        self._log = log or (lambda message: None)
        self._started = False
        self._segments = None
        self._finished = False

    def tick(self, position_s, total_s):
        """One playback sample (seconds). Returns `HANDOFF` when the
        countdown was confirmed (the wait stops the player), `ABORT` when
        Kodi is shutting down, else None."""
        if self._finished:
            return None
        try:
            return self._step(position_s, total_s)
        except Exception as exc:  # noqa: BLE001 - the outro countdown is a convenience; any failure keeps the old behaviour
            self._log('outro countdown failed: %r' % (exc,))
            self._finished = True
            return None

    def _step(self, position_s, total_s):
        if not self._started:
            self._started = True
            self._spawn(lambda: self._look_up(int(total_s)))
            return None
        segments = self._segments
        if segments is None:
            return None
        start_ms = skipsegments.outro_start_ms(segments)
        if start_ms is None or total_s - start_ms / 1000.0 < self._seconds + FIT_MARGIN_S:
            self._finished = True
            return None
        if position_s * 1000 < start_ms:
            return None
        self._finished = True
        self.prepared = self._prepare(self.candidate)
        if self.prepared is None:
            return None
        verdict = self._countdown(self._label, self._seconds)
        if verdict is False:
            return ABORT
        if verdict is None:
            self.prepared = None
            return None
        self.confirmed = True
        return HANDOFF

    def _look_up(self, duration_s):
        try:
            self._segments = self._lookup(*self.identity, duration_s)
        except Exception as exc:  # noqa: BLE001 - a lookup must never raise out of its thread
            self._log('outro lookup failed: %r' % (exc,))
            self._segments = {}
