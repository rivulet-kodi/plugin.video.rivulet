# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""What the service does with a playback's skip segments: the state machine
behind the "Skip intro" button and the auto-skip (pure Python, no
``xbmc*`` imports; the overlay, the seek and the notification are injected).

One `SkipController` serves the service's single player. `begin()` is
called when a Rivulet playback starts: it looks the episode up on a
background thread (`lib.stremio.skipproviders`), so playback never waits
for it. `tick()` is called with the playback position from the service's
sampling loop and decides, from the segments that arrived, whether the
button is up, whether to skip on its own, and whether it was pressed.
`end()` closes everything on stop/end/error, on a new playback and at
shutdown; the overlay never outlives its playback.

Rules the tests pin:

* A segment is acted on at most once per playback (`done`): after the
  button was pressed or dismissed, or after an auto-skip, seeking back
  into it neither re-skips nor re-shows the button.
* Auto-skip is for intros and recaps only. Credits are never skipped on
  their own, and a known post-credits scene is never skipped at all: the
  credits button then lands on its start.
* The credits button is shown unless the next-episode countdown owns the
  credits. That is not guessed from the settings: the add-on process
  (`lib.outrobinge`) publishes `outro_countdown: True` in the now-playing
  context only once it has the next episode's streams ready before the
  credits start, and withdraws it when the countdown was declined or did
  not fit. A countdown that never comes (no streams, no fit, lookup
  failure) therefore never leaves the viewer without the button.
* The button is only up over fullscreen video: a windowed video or another
  screen on top hides it, and it returns when fullscreen does.
* Only a trusted outro (`lib.skipsegments.trusted_outro_start_ms`) feeds
  the watched rule, via `outro_start_ms()`; the context's own value (the
  add-on process' lookup) takes precedence in the service.
* Everything is best effort: a failing overlay, seek or notification is
  logged and swallowed, never raised into the playback loop.
"""
import threading

from lib import skipsegments as seg
from lib.stremio import skipproviders

SETTING_ENABLE = 'skip_segments_enable'
SETTING_AUTO = 'skip_segments_auto'
SETTING_OUTRO = 'skip_segments_outro'

#: strings.po ids of the button label per kind, and the "Skipped ..." toast.
BUTTON_STRINGS = {
    seg.INTRO: 30681,
    seg.RECAP: 30682,
    seg.OUTRO: 30683,
}
POST_CREDITS_BUTTON_STRING = 30684
SKIPPED_STRINGS = {
    seg.INTRO: 30685,
    seg.RECAP: 30686,
}

#: Polling faster than the supervision's usual 2 s only starts this close
#: before a segment, so the button is up within a moment of its start.
APPROACH_MS = 4000

#: The kinds that get a button, in the order they are looked up.
_BUTTON_KINDS = (seg.INTRO, seg.RECAP, seg.OUTRO)
_AUTO_KINDS = (seg.INTRO, seg.RECAP)


def _spawn_thread(target):
    thread = threading.Thread(target=target, name='rivulet-skip-segments', daemon=True)
    thread.start()


def _lookup_line(identity, duration_s, segments):
    """The one line a playback's lookup is logged as: the episode, what
    was kept (with source and quality), how each provider answered and what
    was dropped."""
    imdb, season, episode = identity
    what = imdb if season is None else '%s S%dE%d' % (imdb, season, episode)
    return 'skip: %s (duration %ds): %s; %s' % (
        what, duration_s or 0, seg.describe(segments), getattr(segments, 'report', '') or 'providers unknown')


class _Playback:
    """The skip state of one playback."""

    def __init__(self):
        #: None until the lookup answered, then `{kind: Segment}` (maybe empty).
        self.segments = None
        #: Kinds already acted on (skipped, dismissed or auto-skipped).
        self.done = set()
        #: The segment the overlay is currently up for.
        self.shown = None
        self.last_ms = 0


class SkipController:
    def __init__(self, setting_bool, overlay, notify, log, lookup=skipproviders.lookup, spawn=_spawn_thread,
                 info=None):
        """`setting_bool(key, default)`, `notify(string_id)`, `log(message)`
        and `spawn(target)` are plain callables; `overlay` has the
        `SkipOverlay` surface (`show(string_id)`, `hide()`, `take_press()`,
        `take_dismiss()`). `log` takes failures; `info(message)` (optional)
        takes the one-line account of what the feature did."""
        self._setting_bool = setting_bool
        self._overlay = overlay
        self._notify = notify
        self._log = log
        self._info = info or (lambda message: None)
        self._lookup = lookup
        self._spawn = spawn
        self._playback = None

    # -- lifecycle ----------------------------------------------------------

    def begin(self, context, duration_s):
        """A Rivulet playback started: look its segments up in the
        background. `duration_s` is what Kodi reports (0 when unknown)."""
        self.end()
        try:
            if not self._setting_bool(SETTING_ENABLE, True):
                return
            identity = seg.identity_from_context(context)
            if identity is None:
                return
            playback = _Playback()
            self._playback = playback

            def work():
                try:
                    playback.segments = self._lookup(*identity, duration_s)
                    self._info(_lookup_line(identity, duration_s, playback.segments))
                except Exception as exc:  # noqa: BLE001 - a lookup must never raise out of its thread
                    self._log('skip segments lookup failed: %r' % (exc,))
                    playback.segments = {}

            self._spawn(work)
        except Exception as exc:  # noqa: BLE001 - never disturb a starting playback
            self._playback = None
            self._log('skip segments not started: %r' % (exc,))

    def end(self):
        """Playback is over (or replaced, or Kodi is quitting): drop the
        state and close the overlay."""
        self._playback = None
        self._hide()

    def hide_overlay(self):
        """Close the button but keep the playback's segments: Kodi no
        longer plays the video, yet the terminal callback (whose final push
        reads `outro_start_ms`) has not arrived."""
        playback = self._playback
        if playback is not None:
            self._hide(playback)

    def active(self):
        """Whether a playback is being watched for segments."""
        return self._playback is not None

    # -- queries ------------------------------------------------------------

    def segments(self):
        """The current playback's segments (empty until the lookup is done)."""
        playback = self._playback
        return playback.segments or {} if playback is not None else {}

    def outro_start_ms(self):
        """Start of this playback's credits when it is a trusted one and the
        user lets it count (`SETTING_OUTRO`), else None."""
        start = seg.trusted_outro_start_ms(self.segments())
        if start is None or not self._setting_bool(SETTING_OUTRO, True):
            return None
        return start

    def wants_fast_poll(self):
        """True while the position is inside or about to enter a segment
        (or the button is up), so the service samples faster than usual."""
        playback = self._playback
        if playback is None or not playback.segments:
            return False
        if playback.shown is not None:
            return True
        ms = playback.last_ms
        for kind in _BUTTON_KINDS:
            segment = playback.segments.get(kind)
            if segment is not None and kind not in playback.done \
                    and segment.start_ms - APPROACH_MS <= ms < segment.end_ms:
                return True
        return False

    # -- the playback tick ---------------------------------------------------

    def tick(self, position_s, seek, countdown_armed=False, fullscreen=True):
        """Act on one position sample. `seek(seconds)` moves the player;
        `countdown_armed` is the add-on process' promise to run the
        next-episode countdown at the credits (it owns them then);
        `fullscreen` whether the video is on the fullscreen window."""
        playback = self._playback
        if playback is None or not playback.segments:
            return
        try:
            position_ms = int(position_s * 1000)
        except (TypeError, ValueError, OverflowError):
            return
        playback.last_ms = position_ms
        try:
            self._step(playback, position_ms, seek, countdown_armed, fullscreen)
        except Exception as exc:  # noqa: BLE001 - the overlay/seek must never disturb playback
            self._log('skip segments tick failed: %r' % (exc,))
            self._hide()

    def _step(self, playback, position_ms, seek, armed, fullscreen):
        shown = playback.shown
        if shown is not None:
            if self._overlay.take_press():
                self._skip(playback, shown, seek, position_ms)
                return
            if self._overlay.take_dismiss():
                playback.done.add(shown.kind)
                self._info('skip: %s button dismissed with Back at %.1fs' % (shown.kind, position_ms / 1000.0))
                self._hide(playback)
                return
        segment = self._current(playback, position_ms, armed)
        if segment is None:
            if shown is not None:
                self._hide(playback)
            return
        if segment.kind in _AUTO_KINDS and self._setting_bool(SETTING_AUTO, False):
            self._hide(playback)
            self._skip(playback, segment, seek, position_ms, automatic=True)
            return
        if not fullscreen:
            if shown is not None:
                self._hide(playback)
            return
        if shown is not segment:
            try:
                self._overlay.show(self._button_string(playback, segment))
            except Exception as exc:  # noqa: BLE001 - a button that cannot be drawn is given up on, not retried every tick
                self._log('skip overlay failed: %r' % (exc,))
                playback.done.add(segment.kind)
                self._hide(playback)
                return
            playback.shown = segment
            self._info('skip: %s button shown at %.1fs (segment %.1f-%.1fs)' % (
                segment.kind, position_ms / 1000.0, segment.start_ms / 1000.0, segment.end_ms / 1000.0))

    def _current(self, playback, position_ms, armed):
        """The segment to act on at `position_ms`: one that is not done yet,
        and (for credits) one the countdown does not own (`armed`)."""
        for kind in _BUTTON_KINDS:
            segment = playback.segments.get(kind)
            if segment is None or kind in playback.done:
                continue
            if not segment.start_ms <= position_ms < segment.end_ms:
                continue
            if kind == seg.OUTRO and armed:
                continue
            return segment
        return None

    @staticmethod
    def _target(playback, segment):
        """Where skipping `segment` lands: its end, except that credits
        before a known post-credits scene stop at the scene's start."""
        if segment.kind == seg.OUTRO:
            post = playback.segments.get(seg.POST_CREDITS)
            if post is not None:
                return post.start_ms
        return segment.end_ms

    @staticmethod
    def _button_string(playback, segment):
        if segment.kind == seg.OUTRO and seg.POST_CREDITS in playback.segments:
            return POST_CREDITS_BUTTON_STRING
        return BUTTON_STRINGS[segment.kind]

    def _skip(self, playback, segment, seek, position_ms, automatic=False):
        playback.done.add(segment.kind)
        self._hide(playback)
        target_ms = self._target(playback, segment)
        try:
            seek(target_ms / 1000.0)
        except Exception as exc:  # noqa: BLE001 - a failed seek only costs the skip
            self._log('skip segments seek failed: %r' % (exc,))
            return
        self._info('skip: %s %s, seek %.1fs -> %.1fs' % (
            segment.kind, 'auto-skipped' if automatic else 'button pressed', position_ms / 1000.0, target_ms / 1000.0))
        if automatic:
            self._notify(SKIPPED_STRINGS[segment.kind])

    def _hide(self, playback=None):
        if playback is not None:
            playback.shown = None
        try:
            self._overlay.hide()
        except Exception as exc:  # noqa: BLE001 - closing is best effort
            self._log('skip overlay close failed: %r' % (exc,))
