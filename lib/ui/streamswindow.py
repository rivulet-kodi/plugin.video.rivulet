# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""StreamsWindow: the resolved-source picker for one title/episode -
Rivulet's custom replacement for the classical `streams()` directory.

Picking a row resolves and plays it DIRECTLY via
`lib.ui.player.play_direct` (no ADDON_HANDLE/`setResolvedUrl` - see that
function's docstring), so Kodi's player takes over the full screen.

Once playback actually starts and later stops - or never starts at all
within a short timeout, see `_wait_for_playback_end()` - `open_streams()`
reopens a fresh `StreamsWindow` over the SAME already-fetched
pairs/heading/art/poster (no addon re-fetch) so the user lands back on
the picker instead of falling all the way through to Kodi's main menu;
"Back" out of THAT reopened window is what finally returns control to
whatever opened `open_streams()` in the first place. Consequently
`open_streams()` now only ever returns False: once for the user backing
out of a window (the first one, or a reopened one) with no pick, and
once more for a fetch/window failure - it never returns True. Every
`if open_streams(...): self.close()` (or `return open_streams(...)`)
branch up the call chain (`DetailWindow`, and `SearchWindow` via `open_detail`) is consequently dormant: those
callers stay open underneath for the round trip's "reopen" to sit on
top of, and simply resume (natural Back navigation) once
`open_streams()` finally returns.

The wait between "play" and "reopen" is phase 2 of `lib.ui.uicommon`'s
three UI phases (see its "UI phases" notes): from the handoff until Kodi
has announced the player closed - which is after CVideoPlayer::CloseFile()
returned, up to seconds after `isPlaying()` went False - every Rivulet
screen ignores input and a Kodi re-run of the plugin root is a no-op. Only
then does the phase end and ONE picker open.

`open_streams()`/`StreamsWindow.start()` also take optional `heading`/
`art` context kwargs (`heading='<title>'`, `art={'poster': ...,
'fanart': ...}`) - the pre-agreed cross-agent contract `DetailWindow`
(an episode's "<Show> - SxxExx <Title>" + the show's own art) and
`ShowcaseWindow`'s movie path (the movie's own title/art) both call into.
Both default to "nothing supplied" (`''`/`None`) so a bare `poster=`
kwarg, or no context at all, keeps every pre-existing call site working
unchanged: an empty heading falls back to a generic localized "Streams"
title, and no `art` simply means the side poster panel stays empty.

`meta` is a similar optional caller-context kwarg - the same Stremio
meta dict `DetailWindow`/`ShowcaseWindow`/`open_detail()` already have in
hand - rendered read-only into the side info panel (year/runtime/
rating/genres, plus a single-provider dedupe note); omitted or `None`
leaves that panel empty exactly like today.

`open_streams()`/`StreamsWindow.start()` also take an optional
`video_id=None` kwarg - the id of the episode whose streams are being
shown, threaded from `lib.ui.detailwindow`'s episode click (the only
caller that has one; a movie or any other context-free call keeps
defaulting to `None`, so nothing below ever runs for it). Once playback
of that episode ends NATURALLY (played through to completion, not
stopped by the user - see `_wait_for_playback_end()`), if it's a
series, the 'binge_enable' setting is on, `meta['videos']` has a next
episode (`lib.ui.binge.next_video()`), and that episode's own streams
can be fetched, `_try_binge_watch()` shows a cancellable/skippable countdown
offering to auto-play it - see that
function's docstring for exactly how it reuses `play_direct()`'s
`item_meta=`/`on_ready=close_windows_for_playback` contract and loops
for the episode after that. The user stopping the episode instead of
letting it end, cancelling the countdown, a monitor abort, no next
episode, or no fetchable stream for it all fall back to the
SAME "reopen the picker" round trip described above - `open_streams()`
still only ever returns False. The picker reopens for the LAST episode the
chain auto-played (with that episode's sources), not the one it started
from.

When a crowd-sourced credits start is known for the episode
(`lib.skipsegments`; the 'skip_segments_outro' setting), the same
countdown opens over the still-playing video at that point instead
(`lib.outrobinge.OutroBinge`, ticked by `_wait_for_playback_end()`), and
letting it run out stops the player and continues exactly as a natural end
would, without a second countdown. Backing out of it, or no known/fitting
credits, leaves the end-of-file behaviour above untouched.

The header carries the same clickable Genres / Cast / Directors /
Writers chips as the series page (`lib.ui.creditsrow`, control
`CREDITS`), built from `meta`'s links - this is the only place a movie,
which skips `DetailWindow`, shows them. No links hides the row.

Every installed addon's own stream fetch runs CONCURRENTLY, not one at
a time: real user logs showed the old serial `for` loop - each addon
call bounded by `AddonClient`'s own 15s timeout - taking as long as
27.6s to open this picker, and 5.0s even in the ordinary case, because
one slow or unresponsive addon held up every addon queued behind it
(`streamswindow: 1 addon(s) failed` on every single fetch, whether or
not that addon was the slow one). `_fetch_stream_pairs()` (still used
by `_try_binge_watch()`) fetches every addon concurrently but still
blocks until all of them answer; `open_streams()` goes
further and opens the picker as soon as the FIRST addon answers with
streams. A timeout or error is retried silently (see
`_STREAM_ATTEMPTS`) while the spinner stays up; an empty success is
the addon's answer and is not retried. The rest stream their own
results in live onto the open
`StreamsWindow` (`StreamsWindow.add_pairs()`/`set_loading()`) exactly
like `infowindow.ShowcaseWindow`'s background meta-enrich worker feeds
an already-open coverflow - see that module's docstring and
`add_pairs()`'s own docstring below for the worker->GUI handoff both
share. That live phase only ever feeds the FIRST window a picker opens;
every reopen after a played pick (or a binge-watched one) works off
whatever `StreamsWindow.pairs` had already accumulated by then, a
static snapshot, never resumes listening for more addons.
"""
import queue
import threading

import xbmcgui

from lib import outrobinge, scrobble, skipsegments
from lib.stremio import streaminfo
from lib.ui.binge import next_video, pick_binge_stream
from lib.ui.creditsrow import CREDITS, fill_credits, open_credit
from lib.ui.dependencies import get_client, get_store
from lib.ui.playbackmeta import episode_code, format_hms, stall_point, stall_resume_ms
from lib.ui.uicommon import (
    CANCELLED,
    BaseWindow,
    busy_dialog,
    close_quietly,
    close_windows_for_playback,
    deliver_queued_input,
    end_player_phase,
    escape_label,
    gated_input,
    open_window,
    take_ui_show_request,
)
from lib.ui.urlutil import sized_image

BACKGROUND = 30000
LIST = 30002
POSTER = 30004
HEADING = 30005
INFO_PANEL = 30008
#: The left column's "NN SOURCES" / "NN ADDONS" / "NN CACHED" summary -
#: three separate labels (see StreamsWindow.xml) rather than 3 lines of
#: INFO_PANEL, since a textbox only supports one font/colour for its
#: whole content and the CACHED line needs its own green tint.
SOURCES_COUNT = 30100
ADDONS_COUNT = 30101
CACHED_COUNT = 30102

#: Cap on concurrent addon HTTP calls a streams fan-out below opens at
#: once - mirrors `lib.ui.views._MAX_ADDON_WORKERS`'s bounded-pool
#: convention (kept as its own local constant, since each fan-out point
#: in this addon bounds its OWN pool rather than sharing one - this one
#: also runs on low-power ARM boxes, where an unbounded thread-per-addon
#: fan-out would be its own liability). Each AddonClient call still
#: carries its own 15s timeout; this only lets that timeout run
#: concurrently across addons instead of serializing N of them one
#: after another - see the module docstring for the measured 5.0s/
#: 27.6s cost of the old serial loop this replaces.
_MAX_STREAM_ADDON_WORKERS = 8

#: strings.po id for the transient "more sources still loading" line
#: `StreamsWindow._rebuild_list()` appends to INFO_PANEL while
#: `open_streams()`'s fan-out still has an addon outstanding.
_LOADING_STRING_ID = 30185

#: strings.po ids for the left column's localized 'SOURCES: N' / 'ADDONS: N'
#: / 'CACHED: N' summary counts (see _rebuild_list()). Deliberately
#: `Label: %d` rather than 'N SOURCE' / 'N SOURCES' pairs: the catalogs
#: have no plural-form machinery, and a one-vs-many pick is wrong for
#: Polish, Russian, Arabic and Turkish at most values.
_SOURCES_STRING_ID = 30200
_ADDONS_STRING_ID = 30202
_CACHED_STRING_ID = 30208

#: strings.po id for the range terminator a still-running series gets in
#: place of a dangling dash ('2022–now') - see `_rebuild_list()`. The
#: same id DetailWindow and the coverflow hero use.
_NOW_STRING_ID = 30234

#: resources/settings.xml keys for the four 'playback_*' stream-filter
#: controls (see that file's 'playback' category). Read fresh on every
#: `_rebuild_list()` call by `_read_stream_filters()` below rather than
#: cached anywhere on the window - Kodi's Settings dialog is its own
#: modal the user can open and change these in without ever closing
#: this picker first.
_MIN_QUALITY_SETTING = 'playback_min_quality'
_MAX_SIZE_GB_SETTING = 'playback_max_size_gb'
_EXCLUDE_CAM_SETTING = 'playback_exclude_cam'
_CACHED_ONLY_SETTING = 'playback_cached_only'
#: "My player decodes Dolby Vision FEL" (ranks FEL > P7 > ... first) and its
#: dependent "Only Dolby Vision FEL streams" (a `filter_streams()` axis).
#: Read like the filters above: fresh, never cached on a window.
_DV_FEL_SETTING = 'playback_dv_fel'
_DV_FEL_ONLY_SETTING = 'playback_dv_fel_only'

#: `playback_min_quality`'s select values -> `streaminfo.filter_streams()`'s
#: `min_height`. 'any' (and anything unrecognised, e.g. a stale value
#: left over from a settings.xml downgrade) maps to 0, filter_streams()'s
#: own "no filtering on this axis" sentinel.
_MIN_QUALITY_HEIGHTS = {'480p': 480, '720p': 720, '1080p': 1080, '2160p': 2160}

#: strings.po ids for the INFO_PANEL's "N hidden by filters" line and the
#: "filters matched nothing" fallback notice - see `_rebuild_list()`'s
#: filtering step. Count-neutral for the same reason as the summary
#: counts above.
_HIDDEN_STRING_ID = 30262
_FILTERS_MATCHED_NOTHING_STRING_ID = 30264
#: "Dolby Vision FEL/P7 hidden by the size limit: %d" (count-neutral).
_DV_SIZE_HIDDEN_STRING_ID = 30680

#: Settle pause between "Kodi announced the player closed"
#: (`_wait_for_playback_end()`) and the player phase ending
#: (`uicommon.end_player_phase()`): spent calling into Kodi, which is what
#: delivers - to screens still ignoring input - whatever was queued while
#: the player owned the screen, so none of it reaches the picker that opens
#: right after. Also reused after each binge-watching auto-played episode,
#: below.
_REOPEN_SETTLE_SECONDS = 0.5

#: `_wait_for_playback_end()`'s default `start_timeout` - how long it
#: waits for `xbmc.Player().isPlaying()` to first report True before
#: giving up on a stream that never actually started. Raised from an
#: original 20.0: a live desktop measurement of an inputstream.adaptive
#: (HLS/DASH) stream opening through Kodi's player showed a real 19.8s
#: gap between `play_direct()` returning and `isPlaying()` finally going
#: True - a slower device, or a plain ffmpeg-fallback stream competing
#: for CPU with muxing, has essentially no margin left at 20.0. This is
#: purely an upper BOUND on the give-up wait, not a floor a fast stream
#: is held to: the poll loop below breaks the instant `isPlaying()` goes
#: True, and every `tick`-second step still re-checks `monitor.
#: waitForAbort()`, so a user cancel/Kodi shutdown during that wait
#: exits within one `tick`, exactly as promptly as before this change.
_PLAYBACK_START_TIMEOUT_SECONDS = 45.0

#: Upper bound on how long `_wait_for_playback_end()` waits, AFTER
#: `isPlaying()` went False, for Kodi's stop/end/error callback. Kodi flips
#: `isPlaying()` at the START of CVideoPlayer::CloseFile() but announces the
#: callbacks only once it RETURNED - and CloseFile() cannot return while the
#: HTTP cache thread is blocked in a read it has no way to cancel (kodi.log
#: 01:07:53.96 CloseFile -> 01:07:59.98 "finished waiting": 6s, against a
#: torrent whose next piece had not arrived; the service's callback landed at
#: 01:08:00.137). The reopen must wait for that, or the new window is queued
#: behind a frozen GUI thread and the Videos window's own refresh lands on top
#: of it. Generous because a stalled read can take `curllowspeedtime` once
#: per try, i.e. curllowspeedtime x (curlretries + 1): 40s with
#: resources/advancedsettings.xml installed, 60s with Kodi's defaults (20s,
#: 2 retries), which is what most users run. 60 would race that; on expiry
#: the wait gives up and reopens anyway, so a callback that never comes
#: cannot strand the user on an empty screen.
_PLAYER_CLOSE_TIMEOUT_SECONDS = 75.0

#: resources/settings.xml keys for the two binge-watching controls.
_BINGE_ENABLE_SETTING = 'binge_enable'
_BINGE_COUNTDOWN_SETTING = 'binge_countdown'

#: Fallback/floor for the 'binge_countdown' setting - mirrors its own
#: <default>/<constraints><minimum> in resources/settings.xml.
_BINGE_COUNTDOWN_DEFAULT_SECONDS = 10
_BINGE_COUNTDOWN_MIN_SECONDS = 3

#: Stall recovery (`_recover_stalled_playback()`): Kodi announces a stream whose
#: data stopped arriving as a natural end (`playbackmeta.STALL_SLACK_SECONDS`),
#: so a stall is replayed from where it stopped instead of auto-playing the
#: next episode. At most this many replays per playback...
_MAX_STALL_RECOVERIES = 3

#: ...and a replay that does not get at least this far past the previous
#: replay's start has made no progress (the swarm is dead there, or the
#: file's reported duration is wrong and it really ended): give up.
_STALL_MIN_PROGRESS_MS = 30000

#: strings.po id of the "Playback stalled at %s, buffering again" notice.
_STALL_NOTICE_STRING_ID = 30674

#: strings.po ids for the countdown dialog: the heading, and the
#: '%s'/'%d'-parameterized "Playing <label> in <N> s" message, which
#: `_binge_countdown()` re-formats on every tick because the remaining
#: seconds are part of the sentence.
_BINGE_DIALOG_HEADING_STRING_ID = 30182
_BINGE_DIALOG_MESSAGE_STRING_ID = 30183


def _read_stream_filters():
    """Read the four 'playback_*' settings into
    `streaminfo.filter_streams()`'s kwargs (see the constants above).
    `playback_max_size_gb` is a GB slider - a human picks a size in GB,
    not bytes - converted here to the byte unit `filter_streams()`/
    `parse_stream()`'s own `size_bytes` already uses."""
    from lib.ui.compat import ADDON, setting_bool, setting_int

    min_quality = ADDON.getSetting(_MIN_QUALITY_SETTING) or 'any'
    max_size_gb = setting_int(_MAX_SIZE_GB_SETTING, 0, minimum=0)
    return {
        'min_height': _MIN_QUALITY_HEIGHTS.get(min_quality, 0),
        'max_size_bytes': max_size_gb * 1024 ** 3,
        'exclude_cam': setting_bool(_EXCLUDE_CAM_SETTING, False),
        'cached_only': setting_bool(_CACHED_ONLY_SETTING, False),
        # The FEL-only axis means nothing without the preference it hangs
        # off (the dependent setting is disabled, but keeps its stored value).
        'dv_fel_only': prefer_dv_fel() and setting_bool(_DV_FEL_ONLY_SETTING, False),
    }


def prefer_dv_fel():
    """Whether the user's player decodes Dolby Vision FEL (default off)."""
    from lib.ui.compat import setting_bool

    return setting_bool(_DV_FEL_SETTING, False)


def _sort_pairs(pairs):
    """`streaminfo.sort_streams()` with the user's `stream_sort` and Dolby
    Vision FEL preference - the one place every picker, merge and binge
    sort reads them, so none can drift."""
    from lib.ui.compat import ADDON

    return streaminfo.sort_streams(
        pairs, key=ADDON.getSetting('stream_sort') or 'quality', prefer_dv_fel=prefer_dv_fel(),
    )


class StreamsWindow(BaseWindow):
    """See module docstring. Built/run via `open_streams()`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pairs = []
        self.stype = 'movie'
        self.sid = None
        self.poster = None
        self.heading = ''
        self.art = None
        self.meta = None
        #: The parsed links behind `CREDITS`' chips, by list position.
        self._credit_links = []
        self.video_id = None
        self.played = False
        self.played_pair = None
        self.played_item_meta = None
        self.end_watcher = None
        #: True once close() has run - add_pairs()/set_loading() become
        #: silent no-ops from then on, so a straggling addon answering
        #: after the user backed out (or after playback started) never
        #: touches a torn-down window. See close()/add_pairs().
        self._closed = False
        #: True while `onClick()` is preparing a pick - see onClick() for
        #: why a second pick arriving meanwhile is dropped.
        self._pick_in_progress = False
        #: Guards `_pending_batches`/`_pending_loading` below - written
        #: by add_pairs()/set_loading() from a background fetch thread,
        #: drained by `_merge_pending()` on the GUI thread only. Mirrors
        #: `infowindow.ShowcaseWindow`'s `_enrich_lock`/`_enrich_pending`
        #: worker->GUI handoff exactly.
        self._pending_lock = threading.Lock()
        self._pending_batches = []
        self._pending_loading = None
        #: True while `open_streams()`'s own fan-out still has an addon
        #: outstanding - renders `_LOADING_STRING_ID`'s status line onto
        #: INFO_PANEL until the last one answers (`set_loading(False)`).
        self._loading = False
        #: The prefix of `self.pairs` (by OBJECT IDENTITY, oldest-first)
        #: LIST currently holds - set by `_rebuild_list()` every time it
        #: runs. `_append_prefix_length()` compares this against a fresh
        #: `self.pairs` to decide whether `_apply_pending()` can append
        #: just the new suffix instead of a full reset()+rebuild - see
        #: both methods.
        self._rendered_pairs = []
        #: The `single_provider` value `_rebuild_list()` used to build
        #: `self._rendered_pairs` above - a second addon's batch turning
        #: a single-provider list into a multi-provider one changes line
        #: 1 of every ALREADY-rendered row (the addon-name dedupe), so
        #: `_append_prefix_length()` must catch that even when every
        #: pair's own identity is unchanged.
        self._rendered_single_provider = None
        #: The `display_pairs` sequence (by OBJECT IDENTITY, in
        #: `self.pairs` order) `_rebuild_list()` last actually put into
        #: LIST - a strict superset check against `self._rendered_pairs`
        #: above is not enough: a pending batch can flip
        #: `_stream_filter_view()`'s "filters matched nothing" fallback
        #: from true to false (the batch gives a previously-starved
        #: filter something real to keep), which changes which of the
        #: OLD prefix's rows are still visible even though none of them
        #: moved and `single_provider` didn't change either -
        #: `_append_prefix_length()` compares against this to catch it.
        self._rendered_visible_pairs = []
        #: `_row_render()`'s cache of each `info` dict's OWN
        #: (line1, line2, properties) row material, keyed by `id(info)` -
        #: see that method's docstring for why only `line1` (never
        #: `line2`/`properties`) needs redoing when `include_addon` flips.
        self._row_cache = {}

    def start(self, pairs, stype, sid, poster=None, heading='', art=None, meta=None, video_id=None):
        """doModal() showing `pairs` (a list of `(info, stream)` as
        `lib.stremio.streaminfo.parse_stream`/`sort_streams` produce).
        `heading`/`art`/`meta` are the optional caller-context kwargs
        described in the module docstring; `video_id` is the episode
        `pairs` belongs to (`None` for a movie or a context-free call -
        see the module docstring's binge-watching paragraph). A caller
        wanting the picker to open before every addon has answered
        calls `set_loading(True)`/`add_pairs()` on this window BEFORE
        this method (see `open_streams()`) - neither is reset here, so
        anything already queued still lands in `onInit()`'s first
        build. Returns True if playback started (the caller should
        also close)."""
        self.pairs = list(pairs or [])
        self.stype = stype
        self.sid = sid
        self.poster = poster
        self.heading = heading or ''
        self.art = art
        self.meta = meta
        self.video_id = video_id
        self.played = False
        self.played_pair = None
        self.played_item_meta = None
        self.end_watcher = None
        self._closed = False
        self._pick_in_progress = False
        if not self.pairs:
            return False
        self.doModal()
        return self.played

    def close(self):
        # Any exit path must stop accepting further live updates before
        # the underlying window (and its controls) actually goes away -
        # see add_pairs()/set_loading()'s own no-op-after-close contract.
        self._closed = True
        super().close()

    def add_pairs(self, pairs):
        """Thread-safe: queue one addon's OWN batch of `(info, stream)`
        pairs - called by `open_streams()`'s streaming fan-out as each
        addon answers, from a background fetch thread, NEVER the GUI
        thread. Mirrors `infowindow.ShowcaseWindow._enrich_fetch()`'s
        worker->GUI handoff exactly: this never touches a control or
        `self.pairs` directly - it only queues the batch, then wakes the
        GUI thread with `Action(noop)`, which lands on `onAction()`'s
        own `_apply_pending()` drain below. A silent no-op once this
        window has closed, or for an empty batch."""
        if not pairs:
            return
        with self._pending_lock:
            if self._closed:
                return
            self._pending_batches.append(list(pairs))
        self._wake()

    def set_loading(self, loading):
        """Thread-safe toggle for the transient "more sources still
        loading" INFO_PANEL line (see `_rebuild_list()`) - `True` while
        `open_streams()`'s fan-out still has an addon outstanding,
        `False` once the last one has answered. Same worker->GUI
        handoff as `add_pairs()`; a silent no-op once this window has
        closed."""
        with self._pending_lock:
            if self._closed:
                return
            self._pending_loading = bool(loading)
        self._wake()

    def _wake(self):
        import xbmc
        xbmc.executebuiltin('Action(noop)')

    def _has_pending(self):
        """True if `add_pairs()`/`set_loading()` queued anything. Cheap (a
        lock and two checks) so `onAction()` can ask on every action,
        mouse-moves included, before touching a single Kodi control."""
        with self._pending_lock:
            return bool(self._pending_batches) or self._pending_loading is not None

    def _merge_pending(self):
        """Pull whatever `add_pairs()`/`set_loading()` queued onto
        `self.pairs`/`self._loading` - GUI thread only. Re-sorts the
        WHOLE list with the user's `stream_sort` setting, since a fast
        addon landing after a slow one can outrank rows already on
        screen. Returns True if anything actually changed, so a caller
        only rebuilds the list when there is something new to show."""
        with self._pending_lock:
            if not self._pending_batches and self._pending_loading is None:
                return False
            batches, self._pending_batches = self._pending_batches, []
            loading, self._pending_loading = self._pending_loading, None
        if batches:
            for batch in batches:
                self.pairs.extend(batch)
            self.pairs = _sort_pairs(self.pairs)
        if loading is not None:
            self._loading = loading
        return True

    def _apply_pending(self):
        """`onAction()`'s live-merge drain - GUI thread only. Rebuilds
        LIST/INFO_PANEL when `_merge_pending()` finds something new.
        `_rebuild_list()` takes an append-only fast path (see
        `_append_prefix_length()`) whenever the previously-rendered rows
        are still an untouched PREFIX of the freshly re-sorted
        `self.pairs` - the common case, since a fast addon landing after
        a slow one usually sorts after what is already on screen.

        Either way, the focused row is re-found by OBJECT IDENTITY (`is`,
        not `==` - two different streams can compare equal as `(info,
        stream)` tuples) in `self._rendered_visible_pairs` - the VISIBLE
        list `_rebuild_list()` just built into LIST - never in raw
        `self.pairs`: a filter can hide any number of pairs ahead of the
        focused one, so a `self.pairs` index and LIST's row index are not
        the same number, and passing the former to `selectItem()` picks
        the wrong row (or one past the end of LIST) the moment filtering
        is involved. Falls back to the same numeric ROW position
        (clamped to the new, possibly-shorter, visible list) when the
        previously-focused pair is no longer visible at all - a filter
        change hid it, or there was no focused pair to begin with -
        since landing on whatever now occupies that slot keeps the
        cursor in a stable spot on screen, rather than jumping to some
        unrelated stream elsewhere in the list just because it happens
        to share the old raw index."""
        if not self._has_pending():
            return
        # Focus is read BEFORE the merge: the row's `position` property is
        # an index into the pre-merge `self.pairs`, which the merge re-sorts.
        control = self.getControl(LIST)
        focused = control.getSelectedItem()
        focus_index = control.getSelectedPosition()
        focus_pair = None
        if focused is not None:
            try:
                pos = int(focused.getProperty('position'))
            except (TypeError, ValueError):
                pos = -1
            if 0 <= pos < len(self.pairs):
                focus_pair = self.pairs[pos]

        if not self._merge_pending():
            return

        start = self._append_prefix_length()
        self._rebuild_list(0 if start is None else start)
        visible = self._rendered_visible_pairs
        if not visible:
            return
        if focus_pair is not None:
            for index, pair in enumerate(visible):
                if pair is focus_pair:
                    control.selectItem(index)
                    return
        control.selectItem(min(max(focus_index, 0), len(visible) - 1))

    def _stream_filter_view(self):
        """`(matched_nothing, display_pairs, hidden_count,
        single_provider, provider_count)` for `self.pairs` and the
        CURRENT 'playback_*' filter settings - shared by
        `_rebuild_list()` (which renders `display_pairs`) and
        `_append_prefix_length()` (which must invalidate its append-only
        fast path the instant filtering changes which addon(s) drive
        the single-provider dedupe, exactly like a raw addon batch
        arriving already does). Computed fresh every call, never cached
        on the window - see `_read_stream_filters()`'s own docstring
        for why.

        `matched_nothing` is true only when the filtered result is
        EMPTY but `self.pairs` itself is not - the "misconfigured
        filter" escape hatch: `display_pairs` then falls back to every
        pair, UNFILTERED, rather than an empty list, so a filter that
        happens to match nothing (e.g. 'minimum quality 2160p' against
        an addon that only found 1080p) can never look indistinguishable
        from `open_streams()`'s own "no sources found" empty-result
        path. `hidden_count` is 0 in that case too - nothing was
        actually left out of what's shown."""
        filters = _read_stream_filters()
        kept_pairs = streaminfo.filter_streams(self.pairs, **filters)
        matched_nothing = bool(self.pairs) and not kept_pairs
        display_pairs = self.pairs if matched_nothing else kept_pairs
        hidden_count = 0
        if not matched_nothing:
            _total, hidden_count = streaminfo.filter_summary(len(self.pairs), len(kept_pairs))
        providers = {info.get('addon') for info, _stream in display_pairs if info.get('addon')}
        single_provider = next(iter(providers)) if len(providers) == 1 else None
        return matched_nothing, display_pairs, hidden_count, single_provider, len(providers)

    def _dv_size_hidden_count(self):
        """FEL/P7 streams only the size limit hides, 0 unless the user
        prefers Dolby Vision FEL: whoever sorts for FEL must be told when the
        size limit quietly removed the very streams they want (a FEL remux is
        often the biggest file). Streams another filter hides are not counted."""
        if not prefer_dv_fel():
            return 0
        filters = _read_stream_filters()
        limit = filters['max_size_bytes']
        if not limit:
            return 0
        others = streaminfo.filter_streams(self.pairs, **dict(filters, max_size_bytes=0))
        return streaminfo.dv_hidden_by_size(others, limit)

    def _append_prefix_length(self):
        """Returns how many of `self.pairs`, counted from the front, are
        the SAME already-rendered run `_rebuild_list()` last built into
        LIST - safe for `_apply_pending()` to leave untouched and only
        append past - or `None` if a full reset()+rebuild is required.
        Three things invalidate the prefix: (1) the re-sort moved one of
        those pairs (checked by OBJECT IDENTITY, `is` - pairs are reused
        across a merge, never rebuilt, see `_merge_pending()`, so an
        unmoved row is still the exact same tuple at the exact same
        index), (2) the single-provider addon-name dedupe
        (`_rebuild_list()`'s `single_provider`) flipped - that changes
        line 1 of every ALREADY-rendered row too, e.g. the picker
        opening on one addon's own results (no addon segment shown) and
        a second addon's batch then arriving (now shown on every row,
        including the ones already on screen) - or (3) which of the OLD
        prefix's pairs `_stream_filter_view()` actually DISPLAYS
        changed, even though none of them moved and `single_provider`
        stayed put: its "filters matched nothing" fallback can flip from
        true to false the instant this same batch gives a previously-
        starved filter something real to keep, which means some rows
        the fallback was showing unfiltered a moment ago are now hidden
        by the very filter that just started matching. Appending only
        the new suffix in that case would leave those stale fallback
        rows on screen forever, since nothing past `start` ever gets
        re-examined - see `self._rendered_visible_pairs`."""
        prev = self._rendered_pairs
        if not prev or len(prev) > len(self.pairs):
            return None
        for old, new in zip(prev, self.pairs):
            if old is not new:
                return None
        _matched_nothing, display_pairs, _hidden_count, single_provider, _n = self._stream_filter_view()
        if single_provider != self._rendered_single_provider:
            return None
        prev_ids = {id(pair) for pair in prev}
        visible_prefix = [pair for pair in display_pairs if id(pair) in prev_ids]
        if len(visible_prefix) != len(self._rendered_visible_pairs):
            return None
        for old, new in zip(self._rendered_visible_pairs, visible_prefix):
            if old is not new:
                return None
        return len(prev)

    def _rebuild_list(self, start=0):
        """Build LIST's rows from `self.pairs[start:]`, INFO_PANEL's text
        and the SOURCES_COUNT/ADDONS_COUNT/CACHED_COUNT summary labels
        from `self.meta`/`self.pairs` - shared by `onInit()` and
        `_apply_pending()`'s live merge so both build rows identically
        (single-provider dedupe included) instead of duplicating this
        logic. `start=0` (the default - `onInit()`'s first build, and
        `_apply_pending()`'s full-rebuild fallback) rebuilds every row
        via reset()+addItems(); `start` > 0 is `_apply_pending()`'s
        append-only fast path (see `_append_prefix_length()`) - only
        `self.pairs[start:]`'s rows get built and appended
        (`control.addItems()`, no `reset()`), instead of reconstructing
        Label/properties Kodi already has on screen for rows that never
        changed. Measured: a 400-stream, 20-addon-batch progressive
        fetch built 4200 rows total the old reset()+rebuild-everything-
        per-batch way (N*(M+1)/2), 400 with this path taken every time -
        it also removes the mid-scroll reset()/redraw that motivated
        `_apply_pending()`'s own focus-preservation workaround in the
        first place. INFO_PANEL and the summary counts below are always
        recomputed in full either way - they're label text, not per-row
        ListItem churn, so there is nothing to save there. Each row's
        ListItem carries both the packed Label/Label2
        (format_label()/format_details()) AND the discrete
        `streaminfo.stream_fields()` properties StreamsWindow.xml's row
        layout reads column-by-column; the packed pair is the skin's own
        fallback for a row with no discretely parsed quality/source/
        addon. Never touches focus - callers position the cursor
        themselves once this returns.

        Rows for a pair `streaminfo.filter_streams()` (via
        `_stream_filter_view()`) drops for the user's 'playback_*'
        settings are skipped here rather than removed from `self.pairs`
        itself - `position` stays a `self.pairs` index either way, so
        `_apply_pending()`'s focus-by-identity restore and this
        method's own append-only fast path both keep working exactly
        as if filtering didn't exist. When the filtered result would be
        EMPTY but `self.pairs` is not, `_stream_filter_view()` falls
        back to showing every pair unfiltered instead - a misconfigured
        filter must never look identical to `open_streams()`'s own "no
        sources found" empty-result path."""
        matched_nothing, display_pairs, hidden_count, single_provider, provider_count = self._stream_filter_view()
        kept_ids = {id(pair) for pair in display_pairs}

        items = []
        for index in range(start, len(self.pairs)):
            pair = self.pairs[index]
            if id(pair) not in kept_ids:
                continue
            info, _stream = pair
            line1, line2, properties = self._row_render(info, include_addon=not single_provider)
            item = xbmcgui.ListItem(line1, label2=line2)
            row_properties = dict(properties)
            row_properties['position'] = str(index)
            item.setProperties(row_properties)
            items.append(item)
        control = self.getControl(LIST)
        if start == 0:
            # reset() before addItems(): a full rebuild - onInit()
            # reopening a screen force-closed for playback, or a live
            # add_pairs() merge whose re-sort touched the already-
            # rendered prefix - onto a retained list would double every
            # item. The append-only path above (start > 0) skips this:
            # its rows are new, past the end of what LIST already has.
            control.reset()
        control.addItems(items)
        self._rendered_pairs = list(self.pairs)
        self._rendered_single_provider = single_provider
        self._rendered_visible_pairs = list(display_pairs)

        from lib.ui.compat import L
        from lib.ui.playbackmeta import in_cinema, year_range

        meta = self.meta or {}
        # A still-running series' open-ended range is closed with the
        # localized "now" rather than left as a dangling dash - see
        # `playbackmeta.year_range()`; DetailWindow and the coverflow
        # hero print the same range from the same id.
        # Every meta field is addon-supplied (untrusted third-party JSON)
        # and goes into INFO_PANEL text, where Kodi evaluates label markup:
        # escape_label() each one, and str() first where a number is
        # legitimate (rating, runtime) since it returns '' for a non-string.
        year = escape_label(year_range(
            meta.get('releaseInfo') or meta.get('year') or '', L(_NOW_STRING_ID)
        ))
        runtime = escape_label(str(meta.get('runtime') or ''))
        # IN CINEMA sits next to the year, as on the coverflow and Home
        # hero (`playbackmeta.in_cinema`, an inferred rule).
        cinema = escape_label(L(30548)) if in_cinema(meta) else ''
        top_line = ' \u00b7 '.join(part for part in (year, cinema, runtime) if part)
        lines = [top_line] if top_line else []
        rating = meta.get('imdbRating')
        if rating:
            lines.append('\u2605 %s' % escape_label(str(rating)))
        raw_genres = meta.get('genres')
        # A hostile or buggy addon can send non-string entries (or a bare
        # string): ' / '.join() would raise out of onInit() and the picker
        # would fail to open.
        genres = [
            escape_label(genre) for genre in (raw_genres if isinstance(raw_genres, (list, tuple)) else ())
            if isinstance(genre, str) and genre
        ][:3]
        if genres:
            lines.append(' / '.join(genres))
        if single_provider:
            # single_provider is an addon-supplied name (untrusted
            # third-party JSON) rendered straight into INFO_PANEL text -
            # escape_label() neutralises any embedded markup first.
            lines.append('via %s' % escape_label(single_provider))
        if matched_nothing:
            lines.append(L(_FILTERS_MATCHED_NOTHING_STRING_ID))
        elif hidden_count:
            lines.append(L(_HIDDEN_STRING_ID) % hidden_count)
            dv_size_hidden = self._dv_size_hidden_count()
            if dv_size_hidden:
                lines.append(L(_DV_SIZE_HIDDEN_STRING_ID) % dv_size_hidden)
        if self._loading:
            lines.append(L(_LOADING_STRING_ID))
        self.getControl(INFO_PANEL).setText('\n'.join(lines))

        # Left column summary counts (design's stacked 'NN SOURCES' /
        # 'NN ADDONS' / 'NN CACHED' lines) - their own labels, not more
        # INFO_PANEL text, since INFO_PANEL is a textbox (one font/colour
        # for its whole content) and CACHED needs its own green tint.
        # `provider_count` is the distinct-addon count already computed
        # by `_stream_filter_view()` above for the single-provider
        # dedupe.
        cached_count = sum(1 for info, _stream in display_pairs if info.get('cached') is True)
        source_count = len(display_pairs)
        addon_count = provider_count
        self.getControl(SOURCES_COUNT).setLabel(L(_SOURCES_STRING_ID) % source_count)
        self.getControl(ADDONS_COUNT).setLabel(L(_ADDONS_STRING_ID) % addon_count)
        # Only debrid streams can be cached. A list of plain torrents and
        # web hosts has nothing to count, and a green "CACHED: 0" over it
        # read as a fault.
        has_cache_state = any(info.get('cached') is not None for info, _stream in display_pairs)
        self.getControl(CACHED_COUNT).setLabel(L(_CACHED_STRING_ID) % cached_count if has_cache_state else '')

    def _row_render(self, info, include_addon):
        """Cache `info`'s own (line1, line2, properties) row material by
        OBJECT IDENTITY across every `_rebuild_list()` call - each
        'playback_*' filter toggle re-runs that loop for every VISIBLE
        pair, and `streaminfo.format_details()`/`stream_fields()` never
        depend on `include_addon` (only `format_label()`'s own gray
        addon-segment does), so recomputing all three on every single
        toggle was pure waste. Only `line1` is redone when
        `include_addon` actually flips (the single-provider dedupe
        changing display_pairs' distinct-addon count) - `line2`/
        `properties` are computed once and kept forever.

        `line2` and the plain-text `properties` values (`release`/
        `flags`/`provider`) are addon-supplied text straight out of a
        third-party JSON payload rendered into a label/skin property -
        `escape_label()` neutralises any embedded `[B]`/`$INFO[...]`/...
        markup before either reaches a control. `line1` is left as-is
        here: `format_label()` packs its OWN intentional BBcode
        (`[COLOR ...]`/`[B]`) around the same untrusted fragments, and
        blanket-escaping the packed result would strip that wrapper
        right along with it - fixing that means escaping the
        interpolated fields inside `format_label()` itself, in
        `lib.stremio.streaminfo` (Kodi-independent, cannot import this
        module's `escape_label()`), not here. Its bare `raw`-text
        fallback (no markup of its own) is escaped instead."""
        cache = self._row_cache
        entry = cache.get(id(info))
        if entry is None or entry['include_addon'] != include_addon:
            line1 = streaminfo.format_label(info, include_addon=include_addon) or escape_label(info.get('raw')) or '?'
            line1 = line1.replace('\r', ' ').replace('\n', ' ')
            if entry is None:
                line2 = escape_label(streaminfo.format_details(info)).replace('\r', ' ').replace('\n', ' ')
                properties = streaminfo.stream_fields(info)
                properties['title'] = escape_label(properties.get('title'))
                properties['release'] = escape_label(properties.get('release'))
                properties['flags'] = escape_label(properties.get('flags'))
                properties['provider'] = escape_label(properties.get('provider'))
                entry = {'line2': line2, 'properties': properties}
                cache[id(info)] = entry
            entry['include_addon'] = include_addon
            entry['line1'] = line1
        return entry['line1'], entry['line2'], entry['properties']

    def onInit(self):
        from lib.ui.compat import L, addon_fanart
        from lib.ui.playbackmeta import resolve_art

        # Open again: ModalStackWindow.doModal() reopens a screen that
        # close_windows_for_playback() force-closed without going through
        # start(), and onClick() refuses picks on a closed window.
        with self._pending_lock:
            self._closed = False

        # Pick up anything open_streams() queued via set_loading()/
        # add_pairs() before doModal() actually opened this window, so
        # the ONE initial build below already reflects it.
        self._merge_pending()

        # resolve_art() folds the legacy `self.poster` kwarg into `art`'s
        # own poster slot before running the poster/fanart/thumb fallback
        # (down to self.meta's own poster/background/logo) every other
        # Rivulet ListItem builder already uses, replacing this window's
        # own hand-rolled fanart-or-poster-or chain.
        effective_art = dict(self.art or {})
        if not effective_art.get('poster') and self.poster:
            effective_art['poster'] = self.poster
        resolved_art = resolve_art(effective_art, self.meta)
        if resolved_art.get('fanart'):
            background = sized_image(resolved_art['fanart'], 'backdrop')
        elif resolved_art.get('poster'):
            background = sized_image(resolved_art['poster'], 'fill')
        else:
            background = addon_fanart()
        self.getControl(BACKGROUND).setImage(background)
        self.getControl(POSTER).setImage(sized_image(resolved_art.get('poster'), 'poster'))
        # self.heading carries a caller-supplied title (a Stremio
        # catalog/meta name off an untrusted third-party addon) straight
        # into a rendered label - escape_label() neutralises any [B]/
        # $INFO[...]/... markup it might contain first.
        self.getControl(HEADING).setLabel(escape_label(self.heading) or L(30041))

        self._rebuild_list()
        self._credit_links = fill_credits(self, self.meta)
        self.setFocusId(LIST)

    @gated_input
    def onAction(self, action):
        # Drain first, on the GUI thread, exactly like
        # infowindow.ShowcaseWindow.onAction() calls _apply_enriched()
        # before its own per-focus work - see add_pairs()/set_loading().
        try:
            self._apply_pending()
        except Exception as exc:  # noqa: BLE001 - a failed live merge must not eat Back
            # An action can land before onInit() or during teardown, when
            # getControl() raises; the user's Back must still close the
            # picker.
            from lib.ui.compat import log
            log('streamswindow: live merge failed: %r' % (exc,))
        super().onAction(action)

    @gated_input
    def onClick(self, control_id):
        if control_id not in (LIST, CREDITS):
            return
        # Kodi queues a window's click callbacks and delivers them on this
        # script thread the next time it calls into Kodi - including from
        # inside a pick that is still preparing (the dialog's update(),
        # Monitor.waitForAbort(), Player.play()) and after this window was
        # closed for the player handoff. Replayed, each queued click started
        # its own "Preparing stream" for another source, nested inside the
        # first and competing with it for the same server (kodi.log: five
        # reopenings in 25s while the first stream failed to open). A pick
        # only counts on an open window with no pick already in progress.
        if self._closed or self._pick_in_progress:
            import xbmc

            from lib.ui.compat import log
            log('streamswindow: ignoring a pick queued while another was in progress', xbmc.LOGINFO)
            return
        self._pick_in_progress = True
        try:
            if control_id == CREDITS:
                open_credit(self, self._credit_links)
            else:
                self._play_focused()
        finally:
            self._pick_in_progress = False

    def _play_focused(self):
        focused = self.getControl(LIST).getSelectedItem()
        if focused is None:
            return
        info, stream = self.pairs[int(focused.getProperty('position'))]

        # An addon's trailer row: played like the Trailer button, under a
        # spinner until it runs, with no resume prompt and no progress.
        # Through play_direct() the screens closed while the engine was
        # still fetching it, leaving nothing on screen for seconds.
        from lib.ui.trailer import play_youtube, stream_trailer_id
        yt = stream_trailer_id(stream)
        if yt:
            play_youtube(yt, self.heading or (self.meta or {}).get('name'))
            return

        # item_meta carries the content title/art/meta this window
        # already has in hand (see the module docstring's heading/art/
        # meta kwargs) into the player's OSD - only the keys actually
        # known are included, so a bare "no context" open still behaves
        # exactly like item_meta=None to play_direct(). on_ready fires
        # right before Kodi actually starts playing (play_direct()'s own
        # docstring), and _close_for_player_handoff() below is what
        # tears down every OTHER live screen AND this picker itself at
        # that exact instant, so no Rivulet modal - not even this one -
        # is still live when xbmc.Player().play() runs. This window is
        # closed WITHOUT _closed_for_playback, unlike its ancestors, so
        # ModalStackWindow.doModal() does not immediately reopen it;
        # open_streams()'s own reopen loop is what brings the picker
        # back once playback actually ends.
        item_meta = {}
        # self.heading/meta name are both addon-supplied text flowing
        # into play_direct()'s OSD ListItem label - escape_label()
        # neutralises any embedded markup before that happens.
        label = escape_label(self.heading or (self.meta or {}).get('name') or '')
        if label:
            item_meta['label'] = label
        art = self.art or ({'poster': self.poster} if self.poster else None)
        if art:
            item_meta['art'] = art
        if self.meta:
            item_meta['meta'] = self.meta

        from lib.ui.player import play_direct

        # Built before play() so an onPlayBackError() that fires at once
        # is not missed (new_playback_end_watcher()'s docstring).
        self.end_watcher = new_playback_end_watcher()
        if play_direct(
            stream, self.stype, self.sid, item_meta=item_meta,
            on_ready=lambda: _close_for_player_handoff(self),
            video_id=self.video_id, on_resume=_remember_resume(self.end_watcher),
        ):
            self.played = True
            self.played_pair = (info, stream)
            self.played_item_meta = item_meta
            self.close()  # no-op: on_ready above already closed this window


def _close_for_player_handoff(picker):
    """`play_direct()`'s `on_ready` hook for `StreamsWindow.onClick()`:
    fires immediately before `xbmc.Player().play()` (see that
    function's docstring), so this is the ONE moment every live Rivulet
    modal - including `picker` itself - must already be gone, or Kodi
    keeps routing play/pause and the OSD to whichever WindowXMLDialog
    is still topmost rather than to the player (see uicommon's module
    docstring).

    `close_windows_for_playback(exclude=picker)` tears down every OTHER
    live screen, marking each ancestor `_closed_for_playback` so
    `ModalStackWindow.doModal()` restores it once `open_streams()`'s own
    post-playback reopen loop brings a fresh picker back. `picker`
    itself is then closed the same plain way `onAction()`'s Back
    handling does - deliberately WITHOUT `_closed_for_playback`, since
    that flag would also trip `ModalStackWindow.doModal()`'s own reopen
    loop and pop a second, premature picker up immediately behind the
    player; bringing the picker back afterwards is `open_streams()`'s
    reopen loop's job alone.
    """
    close_windows_for_playback(exclude=picker)
    picker.close()


def new_playback_end_watcher():
    """A `_PlaybackEndWatcher`: a tiny `xbmc.Player` subclass, defined here
    rather than at module scope since this module only ever imports
    `xbmc` lazily inside the functions that need it.

    Kodi delivers `onPlayBack*` callbacks to the `Player` instances that
    exist when the event fires, so the watcher MUST be constructed BEFORE
    the `play()` it watches: one made after `play()` returned misses an
    `onPlayBackError()` that fired at once, and the wait then runs out
    its whole start budget on a stream that already failed. Hand it to
    `_wait_for_playback_end(player=...)`."""
    import xbmc

    class _PlaybackEndWatcher(xbmc.Player):
        """Distinguishes a natural end from a user stop/failure, which
        `isPlaying()` alone cannot - it reports False as soon as
        playback stops for ANY reason - and records that Kodi has
        announced the player closed (`playback_finished`), which is the
        only signal that CVideoPlayer::CloseFile() has returned, and
        whether the stream failed to open at all (`open_failed`: an error
        callback with no `onAVStarted()` since). `onPlayBackEnded()` is not
        trusted blindly: Kodi also announces a stream whose data ran dry as
        ended, which `_wait_for_playback_end()` tells apart by the position
        and records in `stalled_at`."""

        def __init__(self):
            super().__init__()
            self.ended_naturally = False
            self.playback_finished = False
            self.open_failed = False
            #: `(position_ms, duration_ms)` when `_wait_for_playback_end()`
            #: judged an `onPlayBackEnded()` to be a stall (see `playbackmeta.
            #: stall_point()`); None for a real end, a stop or an error.
            self.stalled_at = None
            #: Position (ms) this playback was told to resume at - what the
            #: user accepted in the resume prompt, or a recovery's own replay
            #: point; 0 for a start from the beginning (`_remember_resume()`).
            #: A stall sampled below it predates the resume seek and is
            #: judged at this point (`playbackmeta.stall_point()`).
            self.resume_ms = 0

        def onAVStarted(self):
            # A new item replaced one that was playing (Kodi calls the old
            # item's stop callback first): only a stop AFTER this start counts.
            self.playback_finished = False
            self.open_failed = False

        def onPlayBackEnded(self):
            self.ended_naturally = True
            self.playback_finished = True

        def onPlayBackStopped(self):
            self.ended_naturally = False
            self.playback_finished = True

        def onPlayBackError(self):
            self.ended_naturally = False
            self.playback_finished = True
            self.open_failed = True

    return _PlaybackEndWatcher()


def _remember_resume(watcher):
    """`play_direct(on_resume=...)` hook recording on `watcher` the resume
    point its playback starts at (0 when it starts over): the one position a
    stall recovery may trust over a sample taken before the resume seek."""
    def remember(resume):
        watcher.resume_ms = resume[0] if resume else 0

    return remember


def _wait_for_playback_end(player=None, monitor=None, start_timeout=_PLAYBACK_START_TIMEOUT_SECONDS, tick=0.5,
                           outro=None):
    """`_wait_for_playback_end_loop()`, then whatever `outro` still runs in
    the background (its silent prefetch) is told the playback is over."""
    try:
        return _wait_for_playback_end_loop(player, monitor, start_timeout, tick, outro)
    finally:
        if outro is not None:
            outro.close()


def _wait_for_playback_end_loop(player, monitor, start_timeout, tick, outro):
    """Block until playback `open_streams()` just started has both begun
    and ended, so it can safely reopen the streams picker underneath
    Kodi's player instead of unwinding the whole custom-window stack.

    `play_direct()`/`xbmc.Player().play()` is fire-and-forget - there is
    a short real-world gap before `xbmc.Player().isPlaying()` actually
    reports True - so this first polls up to `start_timeout` seconds (in
    `tick`-second steps) waiting for playback to begin - see
    `_PLAYBACK_START_TIMEOUT_SECONDS`'s own docstring for why the
    default is 45.0, not the original 20.0 (inputstream.adaptive/
    slow-start streams measured close to that ceiling on real
    hardware); a user cancel/Kodi abort during this wait is still seen
    within one `tick` either way - only the GIVE-UP ceiling for a
    stream that never starts at all moved, not how quickly this loop
    reacts to either. If it never does start (resolution failed past
    the point `play_direct()` still returned True, or Kodi itself
    couldn't play the url - an `onPlayBackError()` ends this wait at
    once instead of running out the budget), there is nothing left to wait out: the user
    already saw `play_direct()`'s own failure notification, so this
    returns `(True, False)` (safe to reopen,
    Once playback DOES begin, it polls again until `isPlaying()` goes
    back to False (stopped/finished), then until Kodi has ANNOUNCED the
    player closed (`_await_player_closed()`: the stop/end/error callback,
    fired only after CVideoPlayer::CloseFile() returned - `isPlaying()`
    already reads False at the start of CloseFile(), up to seconds earlier).
    That also guarantees `ended_naturally` is read AFTER the callback that
    sets it, never before it could have been delivered.

    The user may also ask for Rivulet back while the video still plays
    (`uicommon.launch_action()`'s `LAUNCH_SHOW`, issue #73): a show request
    seen during the playing stage ends the wait at once with `(True,
    False)`, so the caller reopens the picker over the still-running video
    - and never auto-plays a next episode on it.

    Returns a `(proceed, ended_naturally)` tuple rather than a bare
    bool, since `isPlaying()` alone cannot tell a natural end apart from
    the user pressing stop. `proceed` keeps the meaning described above
    (and below): False only on a monitor abort or an unexpected
    exception, True otherwise. `ended_naturally` is True only when the
    polled player actually reported Kodi's `onPlayBackEnded()` (played
    through to completion) rather than `onPlayBackStopped()`/
    `onPlayBackError()` (user stop / playback failure); callers use it
    to gate auto-play-next (binge-watching) - it is always False
    whenever `proceed` is False or playback never started.

    Every poll tick is a `monitor.waitForAbort(tick)` call, exactly like
    every other cancellable wait loop in `lib.ui.player` - Kodi shutting
    down mid-wait must be seen within one tick, at either stage, and
    returns `(False, False)` immediately (the caller must NOT reopen
    into a shutting-down Kodi). Any unexpected exception anywhere in
    here (a broken Player/Monitor) degrades to that same `(False,
    False)` - this helper must never raise into
    `StreamsWindow.onClick()`'s caller.

    `outro` is an optional `lib.outrobinge.OutroBinge`, ticked with every
    playback sample: once the credits start it opens the next-episode
    countdown over the video, and when the viewer lets it run out this wait
    stops the player itself and reports `(True, True)` - an end like any
    other, as far as the caller's binge-watching is concerned - instead of
    waiting for the file to finish. Backing out of that countdown changes
    nothing here while the video plays on; once it ends the picker reopens
    instead of a second countdown. A file that ends while the countdown
    still runs counts as the countdown's confirmation (`outro.confirmed`,
    so the caller plays on without asking again); a user stop never does.

    `player`/`monitor` are injectable (unit tests pass tiny fakes);
    an injected `player` is asked for its own `ended_naturally`
    attribute (`getattr(player, 'ended_naturally', False)`) once it
    stops. Production callers pass the `new_playback_end_watcher()` they
    built BEFORE starting playback (so an immediate `onPlayBackError()` is
    not missed); omitting `player` builds one here, after the fact. Its
    `onPlayBackEnded()`/`onPlayBackStopped()`/`onPlayBackError()`
    overrides record which one Kodi actually called.
    """
    import xbmc

    from lib.ui.compat import log

    try:
        if player is None:
            player = new_playback_end_watcher()
        if monitor is None:
            monitor = xbmc.Monitor()

        attempts = int(start_timeout / tick)
        for _attempt in range(attempts):
            if player.isPlaying():
                break
            if monitor.waitForAbort(tick):
                return False, False
            if getattr(player, 'open_failed', False):
                # Kodi reported the stream failed to open: `isPlaying()` will
                # never go True, and waiting out the budget would leave the
                # user locked in the player phase (input ignored, a relaunch
                # swallowed) for up to `start_timeout`. Only the ERROR
                # callback counts here: a plain stop callback may be the
                # stale one of an item this play replaced.
                log('streamswindow: playback failed to open - reopening', xbmc.LOGINFO)
                return True, False
        else:
            # Never started within the budget - play_direct()'s own
            # failure notification already told the user; just reopen.
            # Nothing played, so nothing to binge into.
            return True, False

        last_clock = None
        handed_off = False
        while player.isPlaying():
            sample = _sample_playback_clock(player)
            last_clock = sample or last_clock
            if outro is not None and sample is not None and not handed_off:
                verdict = outro.tick(*sample, still_playing=player.isPlaying)
                if verdict == outrobinge.ABORT:
                    return False, False
                if verdict == outrobinge.HANDOFF:
                    # A stop pressed while the countdown ran is a stop: only a
                    # player that still plays is stopped for the next episode.
                    handed_off = player.isPlaying() and _stop_for_next_episode(player, outro)
                    if not handed_off:
                        outro.confirmed = False
                        outro.prepared = None
            if monitor.waitForAbort(tick):
                return False, False
            if take_ui_show_request():
                log('streamswindow: show requested during playback - reopening over it', xbmc.LOGINFO)
                return True, False
        if not _await_player_closed(player, monitor, tick):
            return False, False
        if outro is not None and not handed_off and outro.outcome is not None:
            ended = getattr(player, 'ended_naturally', False)
            if outro.outcome == outrobinge.INTERRUPTED and ended:
                # The file ended while the credits countdown ran: that is its
                # outcome (play on), not a reason to ask a second time.
                log('streamswindow: outro countdown interrupted by the end of the file, playing on', xbmc.LOGINFO)
                outro.confirmed = True
            elif outro.outcome == outrobinge.INTERRUPTED:
                log('streamswindow: outro countdown interrupted by a user stop, nothing plays next', xbmc.LOGINFO)
                outro.prepared = None           # the viewer stopped: nothing plays next
            elif ended:
                return True, False              # Back on the countdown: not now, as declined
        if handed_off:
            # Stopped by the countdown the viewer confirmed, which is a
            # finished episode: not a user stop, and not a stall.
            player.ended_naturally = True
            return True, True
        ended_naturally = getattr(player, 'ended_naturally', False)
        # A sample below the resume point predates the resume seek (made
        # asynchronously after AV starts): the viewer was asking for the point.
        floor_s = (getattr(player, 'resume_ms', 0) or 0) / 1000.0
        stall = stall_point(*last_clock, floor_s=floor_s) if ended_naturally and last_clock else None
        if stall is not None:
            log('streamswindow: playback ended at %ds of %ds - a stall, not an end'
                % (stall[0] // 1000, stall[1] // 1000), xbmc.LOGINFO)
            player.stalled_at = stall
            player.ended_naturally = ended_naturally = False
        return True, ended_naturally
    except Exception as exc:  # noqa: BLE001 - a wait hiccup must never crash onClick()
        log('streamswindow: wait-for-playback-end failed: %r (treating as stop)' % (exc,), xbmc.LOGWARNING)
        return False, False


def _stop_for_next_episode(player, outro):
    """Stop `player` because the credits countdown ran out. False (and the
    countdown forgotten, so the usual one runs after the natural end) when
    the stop could not be issued."""
    import xbmc

    from lib.ui.compat import log

    try:
        player.stop()
    except Exception as exc:  # noqa: BLE001 - keep playing; the end-of-file countdown still applies
        log('streamswindow: stopping at the credits failed: %r' % (exc,), xbmc.LOGWARNING)
        outro.confirmed = False
        outro.prepared = None
        return False
    return True


def _sample_playback_clock(player):
    """`(getTime(), getTotalTime())` in seconds while the video plays, or
    None when either cannot be read (the injectable test fakes lack them; the
    real ones raise once playback stopped) or the total is not known yet."""
    try:
        position, total = player.getTime(), player.getTotalTime()
    except Exception:  # noqa: BLE001 - a sampling hiccup only costs stall detection
        return None
    return (position, total) if total and total > 0 else None


def _await_player_closed(player, monitor, tick):
    """Block until `player` has announced it is closed (`playback_finished`,
    set by `_wait_for_playback_end()`'s watcher from Kodi's stop/end/error
    callbacks - delivered only when this thread calls into Kodi, which every
    `monitor.waitForAbort(tick)` here does) - see
    `_PLAYER_CLOSE_TIMEOUT_SECONDS` for why `isPlaying()` going False is not
    enough. Returns False only on a monitor abort. A player without the
    attribute (the injectable test fakes) is treated as already closed, and
    a callback that never arrives within the timeout logs a warning and
    proceeds."""
    import xbmc

    from lib.ui.compat import log

    if getattr(player, 'playback_finished', True):
        return True
    for _attempt in range(max(1, int(_PLAYER_CLOSE_TIMEOUT_SECONDS / tick))):
        if monitor.waitForAbort(tick):
            return False
        if getattr(player, 'playback_finished', True):
            return True
    log('streamswindow: no player-closed callback after %.0fs - reopening anyway' % _PLAYER_CLOSE_TIMEOUT_SECONDS,
        xbmc.LOGWARNING)
    return True


#: Cap on how many failing addons the aggregate WARNING below names by
#: addon+category. This is the fix for issue #34: a stale debrid key
#: surfaced in a user's log as nothing but "3 addon(s) failed", because
#: the per-addon detail that would explain WHICH addon and WHY is
#: logged at LOGDEBUG, and that user's own log showed "Disabled debug
#: logging due to GUI setting" - true of every default-settings bug
#: reporter. Naming every failure is fine for a handful of addons, but
#: a genuinely broken install (40 stale/dead addons) must not turn this
#: into one unbounded line - so this caps how many are spelled out by
#: name; anything past the cap is still counted, just folded into a
#: trailing '+N more'.
_MAX_NAMED_ADDON_FAILURES = 8


def _safe_failure_reason(exc):
    """The short, safe-to-log-at-default-level piece of an `AddonError`
    the aggregate WARNING below can name a failing addon by, without
    repeating `_query_addon_streams()`'s own fuller per-addon DEBUG
    detail: `exc.category` - safe-by-construction ONLY for `AddonError`,
    see that class's own docstring in lib/stremio/addons.py: `category`
    is populated exclusively by `_request_error_category()` or a fixed
    literal at `AddonError` raise sites, so it can never be `str(exc)`
    or a url.

    This function is deliberately typed to `AddonError` alone, and
    callers MUST only reach it from an `except AddonError` branch where
    that guarantee actually holds - never via `hasattr(exc, 'category')`
    duck-typing on an arbitrary exception. A bare attribute check is NOT
    the same contract: any other exception type (a parsing error today,
    anything third-party tomorrow) could carry a `category` attribute
    of its own for unrelated reasons, and nothing stops that value from
    being as sensitive as a credential - exactly the leak this WARNING
    exists to avoid. Every other exception must use its own bare type
    name (e.g. 'ConnectionError') instead, computed directly at the
    call site rather than through this function - see
    `_query_addon_streams()`'s generic `except Exception` branch below."""
    return exc.category or type(exc).__name__


def _summarize_addon_failures(failures):
    """Render `failures` (an ordered `[(addon_name, reason), ...]` list
    built by a `consume_next()` closure in both `_fetch_stream_pairs()`
    and `open_streams()`) into the single WARNING-level line that is
    the ONLY failure detail visible to a user on Kodi's default log
    level (issue #34: their log had nothing but the bare count, because
    the per-addon DEBUG lines that would name the cause are silenced by
    "Disabled debug logging due to GUI setting" for every such user).
    Caps the named addons at `_MAX_NAMED_ADDON_FAILURES`; anything past
    the cap is folded into one trailing '+N more' instead of growing
    this single log line without bound."""
    named = failures[:_MAX_NAMED_ADDON_FAILURES]
    detail = ', '.join('%s (%s)' % (addon_name, reason) for addon_name, reason in named)
    remaining = len(failures) - len(named)
    if remaining:
        detail = '%s, +%d more' % (detail, remaining)
    return '%d addon(s) failed: %s' % (len(failures), detail)


def _query_addon_streams(client, transport_url, addon_name, stype, sid):
    """Fetch+parse one addon's own streams for (stype, sid) - the unit
    of work every fan-out below submits CONCURRENTLY (see
    `_MAX_STREAM_ADDON_WORKERS`) instead of the old serial `for` loop's
    one-at-a-time calls (see the module docstring for the measured
    5.0s/27.6s cost that caused). Returns a `(pairs, failed, reason)`
    tuple; `failed` is True on failure, already logged here (an
    `AddonError` at DEBUG, anything unexpected at ERROR) with the
    addon's NAME plus only `safe_url_for_log()`'s safe scheme+host and
    `addon_error_detail()`'s type-plus-safe-category summary (e.g.
    "AddonError (HTTP 401)") - never the raw url or exception text,
    which may embed credentials/paths/queries - so a caller can
    aggregate a single WARNING across every addon's own outcome
    without re-deriving this per-addon detail itself. The name
    matters: the aggregate is only a count, so without it a user
    reporting "addon X's streams never appear" (issue #32) leaves no
    way to tell WHICH addon dropped out. `reason` is the same safe
    detail in short form: `_safe_failure_reason()`'s `AddonError`
    category for the first branch below, or, for any other exception,
    its own bare type name computed directly at that branch (never
    duck-typed through `_safe_failure_reason()` - see that function's
    own docstring for why) - `None` on success - so
    `_summarize_addon_failures()` can name each failing
    addon in the one aggregate line visible at Kodi's default log
    level, where debug logging (and this function's own per-addon
    line) is off (issue #34).

    Parsing runs inside the same guard as the fetch. A stream resource
    is arbitrary third-party JSON: a body that is a bare list rather
    than an object (`.get` -> AttributeError), or one item hostile
    enough to break `parse_stream`, must not escape to the caller. This
    function IS a worker-thread body (`_start_stream_fetch_workers`),
    and an exception escaping it kills that thread before it can queue
    any result at all - which does not just lose this addon, it leaves
    the consumer blocking forever on a result that will never arrive."""
    import xbmc

    from lib.stremio.addons import AddonError, addon_error_detail, safe_url_for_log
    from lib.ui.compat import log

    try:
        results = client.streams(transport_url, stype, sid)
        pairs = [(streaminfo.parse_stream(stream, addon_name=addon_name), stream) for stream in results or []]
    except AddonError as exc:
        log('streamswindow: %s (%s) failed: %s' % (
            addon_name, safe_url_for_log(transport_url), addon_error_detail(exc)), xbmc.LOGDEBUG)
        return [], True, _safe_failure_reason(exc)
    except Exception as exc:  # noqa: BLE001 - see docstring: a worker thread that dies here wedges its consumer
        log('streamswindow: %s (%s) raised %s' % (
            addon_name, safe_url_for_log(transport_url), type(exc).__name__), xbmc.LOGERROR)
        return [], True, type(exc).__name__
    return pairs, False, None


#: First try plus two silent retries. A dead addon used to become
#: "No streams found" (#30030) the moment its one request timed out,
#: and the same tap a second later succeeded. Only a failed attempt
#: is retried — an addon that answers `[]` has nothing, and asking
#: again would only hold the spinner.
_STREAM_ATTEMPTS = 3

#: Short waits between those retries, long enough for a stalled addon
#: to accept a new connection, short enough that the spinner does not
#: feel stuck. Local to this fan-out, the same way
#: `_MAX_STREAM_ADDON_WORKERS` is: each call site bounds its own pool
#: and its own patience.
_STREAM_RETRY_BACKOFF_SECONDS = (0.4, 0.8)


def _pause_before_stream_retry(seconds):
    """Wait out one silent-retry backoff. Returns True if Kodi is
    aborting, in which case the worker should post the failure it
    already has and stop.

    `Monitor.waitForAbort` is what every other spinner-side wait in
    this addon uses: the test stubs return immediately (they advance a
    fake clock), and a timeout of `<= 0` would wait forever on Kodi,
    so a non-positive `seconds` skips the call entirely."""
    if seconds <= 0:
        return False
    import xbmc

    return xbmc.Monitor().waitForAbort(seconds)


def _query_addon_streams_retrying(client, transport_url, addon_name, stype, sid):
    """`_query_addon_streams()` with silent retries on failure only.

    The consumer still sees one `(pairs, failed, reason)` per addon,
    so the spinner stays up until a real stream arrives or every
    attempt has failed. Backing out does not wait for the backoff:
    the consumer polls cancellation on its own thread while this one
    sleeps."""
    pairs, failed, reason = [], True, None
    for attempt in range(_STREAM_ATTEMPTS):
        pairs, failed, reason = _query_addon_streams(
            client, transport_url, addon_name, stype, sid)
        if not failed or attempt + 1 >= _STREAM_ATTEMPTS:
            return pairs, failed, reason
        if _pause_before_stream_retry(_STREAM_RETRY_BACKOFF_SECONDS[attempt]):
            return pairs, failed, reason
    return pairs, failed, reason


def imdb_id_for(meta):
    """The IMDb id (``tt...``) a meta carries, or ``''``. Kodi-free.

    Catalogs keyed by another id (``tmdb:603``, an aggregator's own
    prefix) still name the IMDb id: ``imdb_id`` (Stremio's TMDB addon,
    Cinemeta) or ``behaviorHints.defaultVideoId`` (what Stremio itself
    requests streams with for a movie).
    """
    if not isinstance(meta, dict):
        return ''
    hints = meta.get('behaviorHints') if isinstance(meta.get('behaviorHints'), dict) else {}
    for value in (meta.get('id'), meta.get('imdb_id'), meta.get('imdbId'), hints.get('defaultVideoId')):
        if isinstance(value, str) and value.startswith('tt') and value[2:].split(':')[0].isdigit():
            return value.split(':')[0]
    return ''


def stream_alias(sid, meta):
    """The IMDb-keyed id to ask stream addons for in place of `sid`, or
    ``''`` when `sid` is already IMDb-keyed or no IMDb id is known.
    Kodi-free.

    Most stream addons (Torrentio, AIOStreams' sources...) only take
    ``tt`` ids. A title from a provider list (Netflix, Disney+, Hulu,
    HBO...) can be keyed ``tmdb:...``: every such addon was filtered out
    and the picker said "no streams", while the same title from a search
    (a Cinemeta ``tt`` id) played. A movie maps to the IMDb id; an
    episode to ``tt...:season:episode``, from its entry in the series'
    videos or the id's own trailing numbers. Anime ids
    (`scrobble.NATIVE_PREFIXES`) stay as they are: stream addons take them,
    and their episode numbers do not map onto an IMDb season and episode.
    """
    sid = str(sid or '')
    if not sid or sid.startswith('tt') or sid.startswith(scrobble.NATIVE_PREFIXES):
        return ''
    imdb = imdb_id_for(meta)
    if not imdb:
        return ''
    show_id = str(meta.get('id') or '')
    if sid == show_id:
        return imdb
    if show_id.startswith('tt'):
        # An IMDb-keyed series names its own episodes; ask for them as
        # they are.
        return ''
    for video in (meta.get('videos') or []):
        if not isinstance(video, dict) or video.get('id') != sid:
            continue
        season, episode = video.get('season'), video.get('episode')
        if isinstance(season, int) and isinstance(episode, int):
            return '%s:%d:%d' % (imdb, season, episode)
        return ''
    if meta.get('videos'):
        # An episode id the list does not hold: only its own trailing
        # numbers can say which episode it is.
        _head, season, episode = (sid.rsplit(':', 2) + ['', ''])[:3]
        if sid.count(':') >= 2 and season.isdigit() and episode.isdigit():
            return '%s:%d:%d' % (imdb, int(season), int(episode))
        return ''
    # A movie (no episode list).
    return imdb if sid.count(':') < 2 else ''


def _stream_targets(stype, sid, meta=None):
    """`(descriptor, manifest, request_id)` for every addon that serves
    streams for this title.

    `request_id` is the IMDb alias (`stream_alias`) for an addon that
    takes it, else `sid` for an addon that takes that. The alias wins,
    as Stremio's `defaultVideoId` does: an addon declaring both prefixes
    answers the IMDb id with the sources it actually has. Progress,
    watched state and the library still use `sid`; only the stream
    request changes.
    """
    from lib.stremio.addons import addon_supports

    alias = stream_alias(sid, meta)
    targets = []
    for descriptor in get_store().get_enabled_addons():
        manifest = descriptor.get('manifest') or {}
        if alias and addon_supports(manifest, 'stream', stype, alias):
            targets.append((descriptor, manifest, alias))
        elif addon_supports(manifest, 'stream', stype, sid):
            targets.append((descriptor, manifest, sid))
    import xbmc

    from lib.ui.compat import log

    if alias:
        log('streamswindow: asking for %s streams as %s' % (sid, alias), xbmc.LOGINFO)
    log('streamswindow: asking for %s/%s streams from %d addon(s): %s' % (
        stype, sid, len(targets), ', '.join(
            '%s (%s)' % (manifest.get('name') or manifest.get('id') or '?', request_id)
            for _descriptor, manifest, request_id in targets) or '-'), xbmc.LOGINFO)
    return targets


def _meta_with_imdb(stype, sid, meta):
    """`meta`, or the full meta when `sid` is not IMDb-keyed and `meta`
    (a catalog preview) names no IMDb id. Returns `uicommon.CANCELLED`
    when the user pressed Back on the lookup spinner: that is "go back",
    and carrying on would open a second spinner for the stream fetch that
    needs a second Back."""
    if str(sid or '').startswith('tt') or imdb_id_for(meta):
        return meta
    if isinstance(meta, dict) and meta.get('videos'):
        # A full series meta already: asking again gives the same answer.
        return meta
    from lib.ui.compat import L
    from lib.ui.uicommon import run_cancellable
    from lib.ui.views import _fetch_meta

    try:
        full = run_cancellable(lambda: _fetch_meta(stype, sid), L(30033))
    except Exception as exc:  # noqa: BLE001 - the lookup is a fallback and must not break the picker
        import xbmc

        from lib.ui.compat import log

        log('streamswindow: IMDb meta lookup for %s/%s failed: %s' % (stype, sid, type(exc).__name__),
            xbmc.LOGWARNING)
        return meta
    if full is CANCELLED:
        return CANCELLED
    if not isinstance(full, dict):
        return meta
    # Only the ids are taken: the caller's meta (its art, its episode
    # list) stays what the screens built.
    merged = dict(meta or {})
    # A preview can carry the keys with nothing in them (``imdb_id: null``,
    # ``behaviorHints: {}``): those must not hide the full meta's values.
    for key in ('imdb_id', 'imdbId'):
        if full.get(key) and not merged.get(key):
            merged[key] = full[key]
    full_hints = full.get('behaviorHints') if isinstance(full.get('behaviorHints'), dict) else {}
    own_hints = merged.get('behaviorHints') if isinstance(merged.get('behaviorHints'), dict) else {}
    if full_hints and not own_hints:
        merged['behaviorHints'] = dict(full_hints)
    elif full_hints.get('defaultVideoId') and not own_hints.get('defaultVideoId'):
        # Only the id is added; the preview's other hints stay its own.
        merged['behaviorHints'] = dict(own_hints, defaultVideoId=full_hints['defaultVideoId'])
    if not imdb_id_for(merged) and str(full.get('id') or '').startswith('tt'):
        merged['imdb_id'] = full['id']
    return merged


#: How long each fan-out consumer's `Queue.get()` blocks before giving up
#: and retrying - short enough that `dialog.iscanceled()` keeps getting
#: rechecked while addons are still mid-flight, long enough not to spin
#: the CPU polling an empty queue.
_STREAM_RESULT_POLL_SECONDS = 0.2


def _start_stream_fetch_workers(stype, sid, addons):
    """Fan `_query_addon_streams()` out across a small, genuinely BOUNDED
    pool of raw daemon threads fed by a `queue.Queue` work queue, and
    return the results `Queue` they feed into as `(addon_name, pairs,
    failed, reason)` tuples (`reason` is `None` on success - see
    `_query_addon_streams()`'s own docstring). Exactly
    `min(len(addons), _MAX_STREAM_ADDON_WORKERS)`
    threads are started, each looping `work.get_nowait()` until the work
    queue is empty - bounding BOTH the thread count and the number of
    concurrent addon HTTP calls in flight, unlike spawning one thread per
    addon.

    Deliberately raw `threading.Thread(daemon=True)`, NOT
    `concurrent.futures.ThreadPoolExecutor`: `concurrent.futures.thread`
    registers an atexit hook that JOINS every worker at interpreter
    shutdown regardless of its daemon flag. Measured directly: a single
    addon still inside `AddonClient`'s own 15s timeout blocked process
    exit for a full 6.0s on BOTH Python 3.8 (daemon=True workers) and
    3.13 (daemon=False workers) - `pool.shutdown(wait=False)` does not
    avoid that join, it only stops the POOL itself from waiting, not the
    interpreter's own atexit hook. A raw daemon thread has no such hook:
    the interpreter abandons it outright at exit rather than joining it,
    which is the actual property a fan-out that can return before every
    addon has answered (`open_streams()`) needs."""
    client = get_client()
    work = queue.Queue()
    for entry in addons:
        descriptor, manifest = entry[0], entry[1]
        # `_stream_targets()` adds the id to ask each addon for.
        request_id = entry[2] if len(entry) > 2 else sid
        work.put((descriptor.get('transportUrl'), manifest.get('name', '?'), request_id))
    results = queue.Queue()

    def _worker():
        try:
            while True:
                try:
                    transport_url, addon_name, request_id = work.get_nowait()
                except queue.Empty:
                    return
                addon_pairs, failed, reason = _query_addon_streams_retrying(
                    client, transport_url, addon_name, stype, request_id)
                results.put((addon_name, addon_pairs, failed, reason))
        finally:
            # Drop this thread's private requests session. A fake client
            # has no such method and keeps the object the test substituted.
            release = getattr(client, '_release_worker_session', None)
            if callable(release):
                release()

    for _ in range(min(len(addons), _MAX_STREAM_ADDON_WORKERS)):
        threading.Thread(target=_worker, daemon=True).start()
    return results


def _await_stream_result(results, should_stop=None):
    """Block for the next worker's own `(addon_name, pairs, failed,
    reason)` tuple - in short `_STREAM_RESULT_POLL_SECONDS` slices via a retried
    `Queue.get(timeout=...)` rather than one indefinite `get()`.

    With `should_stop` (a zero-arg callable - the caller's
    `dialog.iscanceled`) each empty slice first lets Kodi deliver the
    window callbacks it has queued (`deliver_queued_input()`; a thread
    parked in `Queue.get()` never reaches Kodi, so a Back press stayed
    undelivered), then returns `None` as soon as `should_stop()` is true
    or Kodi is shutting down. Before this the loop only `continue`d
    inside this function, so the docstring's "keeps re-checking its own
    `dialog.iscanceled()`" never happened: one slow addon held the
    spinner - and Back - hostage for its whole 15 s request timeout.
    Without `should_stop` (the background drain, which has no dialog) it
    blocks until an answer exists, as before."""
    monitor = None
    while True:
        try:
            return results.get(timeout=_STREAM_RESULT_POLL_SECONDS)
        except queue.Empty:
            if should_stop is None:
                continue
            if monitor is None:
                import xbmc

                monitor = xbmc.Monitor()
            if deliver_queued_input(monitor) or should_stop():
                return None


class _StreamAnswerConsumer:
    """The `consume_next()` closure `_fetch_stream_pairs()` and
    `open_streams()` used to each define verbatim - both need the exact
    same "advance by one addon's own answer" step: block on
    `_await_stream_result()`, fold a failing addon into `failures`
    (`(name, reason)`, already safe-to-log per
    `_query_addon_streams()`'s own docstring), or extend a sink list
    with a successful one. `open_streams()`'s own `late_pairs` sink
    needs that extend done under its `pairs_lock` (see that function's
    own docstring on the live->snapshot race) - `_fetch_stream_pairs()`'s
    plain `pairs` list needs no lock at all, nothing else touches it
    concurrently, hence `lock=None` picking the unlocked path.
    `self.consumed` is the running "how many addons have answered"
    count both callers' `busy_dialog.update()` progress bars read;
    calling the instance returns `None` once every addon has answered,
    `(addon_name, addon_pairs)` otherwise - the old closures' own
    contract, unchanged."""

    def __init__(self, results, total, sink_pairs, failures, lock=None):
        self._results = results
        self._total = total
        self._sink_pairs = sink_pairs
        self._failures = failures
        self._lock = lock
        self.consumed = 0

    def __call__(self, should_stop=None):
        if self.consumed >= self._total:
            return None
        answer = _await_stream_result(self._results, should_stop)
        if answer is None:
            return None  # `should_stop` fired: nothing was consumed
        addon_name, addon_pairs, failed, reason = answer
        self.consumed += 1
        if failed:
            self._failures.append((addon_name, reason))
        elif self._lock is not None:
            with self._lock:
                self._sink_pairs.extend(addon_pairs)
        else:
            self._sink_pairs.extend(addon_pairs)
        return addon_name, addon_pairs


def _fetch_stream_pairs(stype, sid, meta=None):
    """The pairs of `_gather_stream_pairs`, whether or not the user
    cancelled (the binge round trip and the picker take what arrived).

    Fetch+parse (not sort) every installed addon's streams for
    (stype, sid) - the exact aggregate pipeline `open_streams()` has
    always run for its own initial fetch, factored out so
    `_try_binge_watch()` can silently re-run it for a next episode's OWN
    id without duplicating the busy_dialog/per-addon-failure bookkeeping.
    Sorting and the "no results" notify()/return-False handling stay the
    CALLER's job - `open_streams()`'s own caller wants a user-visible
    notify(); the binge round trip wants a silent fall-back to reopening
    the picker instead (see `_try_binge_watch()`).

    Every addon is queried CONCURRENTLY (see `_MAX_STREAM_ADDON_WORKERS`)
    rather than one at a time - see the module docstring for why. This
    still BLOCKS until every addon has answered, exactly like the old
    serial loop did - `open_streams()`'s own streaming fan-out is what
    lets THAT caller react before every addon has answered; this
    function's callers (`_try_binge_watch()`, and `open_streams()`
    itself for as long as it used to) want the plain "wait for
    everything, then decide" contract."""
    return _gather_stream_pairs(stype, sid, meta)[0]


def _gather_stream_pairs(stype, sid, meta=None):
    """``(pairs, cancelled)``: `_fetch_stream_pairs` plus whether the user
    backed out of the spinner (then `pairs` is only what had arrived)."""
    import xbmc

    from lib.ui.compat import L, log

    addons = _stream_targets(stype, sid, meta)
    pairs = []
    failures = []
    if not addons:
        return pairs, False

    results = _start_stream_fetch_workers(stype, sid, addons)
    total = len(addons)
    consume_next = _StreamAnswerConsumer(results, total, pairs, failures)

    with busy_dialog(L(30033)) as dialog:
        while True:
            if dialog.iscanceled():
                break
            result = consume_next(dialog.iscanceled)
            if result is None:
                break
            addon_name, _addon_pairs = result
            dialog.update(int(consume_next.consumed * 100 / total), L(30187) % addon_name)
        cancelled = bool(dialog.iscanceled())

    if failures:
        log('streamswindow: %s' % _summarize_addon_failures(failures), xbmc.LOGWARNING)
    return pairs, cancelled


def _stall_replay(stream, stype, sid, item_meta, video_id):
    """`replay(resume)` for `_recover_stalled_playback()`: plays the SAME stream
    again through `play_direct()`, resuming at `resume` (`(position_ms,
    duration_ms)`, which also tells the pre-buffer where to buffer), with the
    same screen hand-off as the binge chain."""
    def replay(resume):
        from lib.ui.player import play_direct

        return play_direct(
            stream, stype, sid, item_meta=item_meta, on_ready=close_windows_for_playback,
            video_id=video_id, resume=resume,
        )

    return replay


def _recover_stalled_playback(watcher, ended_naturally, replay):
    """Replay a stream whose playback `watcher` judged a stall instead of an
    end; returns the `(proceed, ended_naturally)` of the playback that finally
    ended (`_wait_for_playback_end()`'s contract). `watcher` is the one
    `_wait_for_playback_end()` just returned for, `ended_naturally` its result,
    and the caller has already let the player phase end.

    Why: Kodi's cache read gives up after 10 s without data and the player
    then announces `onPlayBackEnded()` - the same callback a finished file
    produces - so a torrent whose data stops arriving (a resume point the
    engine never fetched, a torrent the engine evicted while paused: kodi.log
    "VideoPlayer: eof" at ~37% of the file) made `open_streams()` auto-play
    the next episode. While `watcher.stalled_at` is set, this tells the user,
    waits the same settle the binge chain waits between episodes, and
    `replay((resume_ms, duration_ms))`s from a few seconds before the stall
    with a fresh watcher built BEFORE the play (`new_playback_end_watcher()`).

    The stall position is already floored at the resume point of the playback
    that stalled (`watcher.resume_ms`, applied by `_wait_for_playback_end()`).
    The resume seek is made asynchronously by the service's `onAVStarted`, so
    a playback that dies before AV starts (or whose seek is what starves)
    samples ~0 s with the total already known: kodi.log 00:16:12-00:17:20, an
    AVI torrent whose demuxer open took 58 s (its idx1 index sits at the file
    end), streams open at 00:17:10, "VideoPlayer: eof" at 00:17:20, AV never
    started. Replaying from that 0 would pre-buffer the front, play from the
    start, throw the resume point away and let the service's progress writes
    overwrite it. The floor is the point THIS playback accepted (the prompt's
    answer, or the previous replay's own start), never the progress an
    earlier playback stored: a viewer who answered Start Over has a floor of
    0 and must not be sent to a bookmark they declined. Each replay's watcher
    is given its own start as the floor. The bounds below apply to the
    position.

    Bounded: `_MAX_STALL_RECOVERIES` replays, and a replay must end at least
    `_STALL_MIN_PROGRESS_MS` past where the previous one started, else the
    data is not coming (or the duration is wrong) and retrying forever would
    trap the user in the player phase. Giving up, or `replay()` returning
    False (the re-buffer was cancelled or could not resolve), returns
    `(True, False)`: the picker reopens and the next episode is never
    auto-played. A real natural end after a recovery returns `(True, True)`,
    so binge-watching continues as it always did. A monitor abort returns
    `(False, False)` with the phase ended - also when it is what made
    `replay()` fail: the re-buffer waits on the monitor, so a shutdown
    surfaces as a failed replay, and the picker must not reopen into it."""
    import xbmc

    from lib.ui.compat import L, log, notify

    recoveries = 0
    previous_resume_ms = None
    while True:
        stall = getattr(watcher, 'stalled_at', None)
        if stall is None:
            return True, ended_naturally
        position_ms, duration_ms = stall
        if recoveries >= _MAX_STALL_RECOVERIES:
            log('streamswindow: stalled again at %ds after %d recoveries - giving up'
                % (position_ms // 1000, recoveries), xbmc.LOGINFO)
            return True, False
        if previous_resume_ms is not None and position_ms < previous_resume_ms + _STALL_MIN_PROGRESS_MS:
            log('streamswindow: stalled at %ds, no progress since the replay from %ds - giving up'
                % (position_ms // 1000, previous_resume_ms // 1000), xbmc.LOGINFO)
            return True, False
        resume_ms = stall_resume_ms(position_ms)
        notify(L(_STALL_NOTICE_STRING_ID) % format_hms(position_ms / 1000.0))
        log('streamswindow: playback stalled at %ds of %ds - replaying from %ds'
            % (position_ms // 1000, duration_ms // 1000, resume_ms // 1000), xbmc.LOGINFO)
        watcher = new_playback_end_watcher()
        watcher.resume_ms = resume_ms
        if not replay((resume_ms, duration_ms)):
            return not xbmc.Monitor().abortRequested(), False
        recoveries += 1
        previous_resume_ms = resume_ms
        proceed, ended_naturally = _wait_for_playback_end(player=watcher)
        if not proceed or xbmc.Monitor().waitForAbort(_REOPEN_SETTLE_SECONDS):
            end_player_phase()
            return False, False
        end_player_phase()


def _binge_label(video):
    """'S02E01 \u00b7 Title' - the same shape
    `lib.ui.detailwindow._episode_label()` already renders for the
    episode list, reimplemented here (not imported) so this Kodi-facing
    module never reaches into another window module's private helpers -
    there is no shared, lower-layer module beneath either of them to
    hold one copy instead."""
    title = video.get('title') or video.get('name') or video.get('id') or ''
    return '%s \u00b7 %s' % (episode_code(video.get('season'), video.get('episode')), title)


def _binge_heading(show_name, video):
    """'<Show> \u2013 S02E01 \u00b7 Title' - the OSD label for an
    auto-played binge-watching episode, the same shape
    `lib.ui.detailwindow._episode_heading()` builds for a manually
    picked one."""
    code_and_title = _binge_label(video)
    return '%s \u2013 %s' % (show_name, code_and_title) if show_name else code_and_title


def _binge_item_meta(show_name, video, art, poster, meta):
    """`item_meta` for the next episode's auto-played `play_direct()`
    call - the exact same shape `StreamsWindow.onClick()` builds for a
    user-picked stream (see that method's own comment), just keyed off
    `video`'s own heading instead of the picker's static one, since
    every auto-played episode after the first needs its own OSD title."""
    item_meta = {}
    # `_binge_heading()` embeds `show_name` - a series/catalog title off
    # an untrusted third-party addon - straight into the next episode's
    # OSD ListItem label; escape_label() neutralises any embedded markup.
    label = escape_label(_binge_heading(show_name, video))
    if label:
        item_meta['label'] = label
    effective_art = art or ({'poster': poster} if poster else None)
    if effective_art:
        item_meta['art'] = effective_art
    if meta:
        item_meta['meta'] = meta
    return item_meta


def _binge_countdown(label, seconds, should_stop=None):
    """Thin wrapper around `RivuletCountdown().run()` - the documented
    seam `_try_binge_watch()` calls and the tests pin, kept even though
    it is now a one-liner. Mirrors `_wait_for_playback_end()`'s own
    tri-state contract: True once the countdown runs out uninterrupted
    OR the user skips it via CountdownDialog.xml's OK/Select "play now"
    affordance - a new affordance the old dialog never had, folded into
    the same True the completion case returns since both mean
    "auto-play now" (caller treats them identically; call out the skip
    path in release notes) - None if the user cancelled via Back (fall
    back to reopening the picker - a deliberate "not now", not a Back
    action), or False on a `monitor.waitForAbort()` abort (Kodi
    shutting down - the caller must return False immediately, reopening
    nothing, same as every other abort check in this module).

    `should_stop` (optional, polled every tick) ends the countdown with None:
    the credits countdown runs over a video the viewer may stop meanwhile."""
    import xbmc

    from lib.ui.compat import L
    from lib.ui.dialogs import RivuletCountdown

    # The message embeds the live countdown ("Playing <title> in 8 s"),
    # so it is a per-tick formatter rather than a fixed string - which is
    # also what CountdownDialog.xml's own design copy shows.
    return RivuletCountdown().run(
        L(_BINGE_DIALOG_HEADING_STRING_ID),
        lambda remaining: L(_BINGE_DIALOG_MESSAGE_STRING_ID) % (label, remaining),
        seconds,
        monitor=xbmc.Monitor(),
        should_stop=should_stop,
    )


def _fetch_stream_pairs_quietly(stype, sid, meta, should_stop):
    """`_fetch_stream_pairs()` without the spinner, for a fetch that runs
    while a video plays (`lib.outrobinge`): None when `should_stop()` fired
    before every addon had answered, else the pairs. Failing addons are
    simply absent, as in the spinner variant."""
    addons = _stream_targets(stype, sid, meta)
    pairs = []
    if not addons:
        return pairs
    results = _start_stream_fetch_workers(stype, sid, addons)
    consume_next = _StreamAnswerConsumer(results, len(addons), pairs, [])
    while consume_next(should_stop) is not None:
        pass
    return None if should_stop() else pairs


def _prepare_next_episode(stype, candidate, meta, binge_group, should_stop=None):
    """`(pairs, picked_info, picked_stream)` to auto-play `candidate`, or
    None when nothing playable is left: the streams of every addon, sorted,
    narrowed by the same filters the picker applies to what it shows (an
    auto-play must not pick what the user hid: an uncached torrent under
    "cached only", a CAM release, an oversized remux), then the stream the
    previous episode's `binge_group` points at. `pairs` stays the whole
    sorted list: it is what the picker reopens with for this episode.

    With `should_stop` the fetch is silent and abandoned (None) as soon as it
    fires; without, it runs under the usual spinner."""
    if should_stop is None:
        pairs = _fetch_stream_pairs(stype, candidate.get('id'), meta)
    else:
        pairs = _fetch_stream_pairs_quietly(stype, candidate.get('id'), meta, should_stop)
    if not pairs:
        return None
    pairs = _sort_pairs(pairs)
    playable_pairs = streaminfo.filter_streams(pairs, **_read_stream_filters())
    if not playable_pairs:
        return None
    picked_info, picked_stream = pick_binge_stream(playable_pairs, binge_group)
    return pairs, picked_info, picked_stream


#: resources/settings.xml keys of skip segments read here.
_SKIP_ENABLE_SETTING = 'skip_segments_enable'
_SKIP_OUTRO_SETTING = 'skip_segments_outro'


def _new_outro_binge(stype, meta, sid, video_id, binge_group):
    """The `OutroBinge` that starts the next-episode countdown at the
    credits of the episode now playing, or None when binge-watching would
    not apply anyway or the episode cannot be looked up (not a series, an
    id that is not IMDb's, no next episode, a setting off)."""
    if stype != 'series' or video_id is None or not meta:
        return None
    import xbmc

    from lib.ui.compat import log, setting_bool, setting_int

    if not (setting_bool(_BINGE_ENABLE_SETTING, True) and setting_bool(_SKIP_ENABLE_SETTING, True)
            and setting_bool(_SKIP_OUTRO_SETTING, True)):
        return None
    identity = skipsegments.identity_from_context(
        {'type': stype, 'id': meta.get('id') or sid, 'video_id': video_id})
    candidate = next_video(meta, video_id)
    if identity is None or candidate is None:
        return None
    return outrobinge.OutroBinge(
        identity, candidate,
        setting_int(_BINGE_COUNTDOWN_SETTING, _BINGE_COUNTDOWN_DEFAULT_SECONDS,
                    minimum=_BINGE_COUNTDOWN_MIN_SECONDS),
        lambda cand, should_stop: _prepare_next_episode(stype, cand, meta, binge_group, should_stop),
        _binge_countdown, _binge_label(candidate),
        lambda fields: _publish_to_now_playing(stype, video_id, fields),
        log=lambda message: log('streamswindow: %s' % message),
        info=lambda message: log('streamswindow: %s' % message, xbmc.LOGINFO),
    )


def _publish_to_now_playing(stype, video_id, fields):
    """Merge `fields` into the now-playing context, only while it still is
    the one of `video_id` (the service reads the credits start and the
    countdown promise from it; a context the next playback replaced is
    left alone). Best effort."""
    from lib.ui.compat import log

    try:
        store = get_store()
        context = store.get_now_playing()
        if not context or context.get('live') or context.get('type') != stype \
                or context.get('video_id') != video_id:
            return
        store.set_now_playing(dict(context, **fields))
    except Exception as exc:  # noqa: BLE001 - publishing is a convenience
        log('streamswindow: publishing %s failed: %r' % (sorted(fields), exc))


def _try_binge_watch(stype, meta, poster, art, video_id, played_info, outro=None):
    """After an episode has played through to its NATURAL end (the caller
    only reaches here when `_wait_for_playback_end()` reported
    `ended_naturally`; a user stop never gets this far), try
    to keep going straight into the next one(s) - see the module
    docstring's binge-watching paragraph for the user-facing shape.

    Loops internally rather than telling its caller "keep going": each
    successfully auto-played episode immediately tries the ONE after it
    too, matching the "loop for the episode after that" requirement.
    The chain stops the moment there is nothing left to binge into (not
    a series, no `video_id`/`meta`, the 'binge_enable' setting is off,
    `lib.ui.binge.next_video()` found no next episode, its streams could
    not be fetched, the countdown was cancelled, the auto-played episode
    was stopped rather than played through to its own natural end, or
    `play_direct()` itself failed). Then it returns `None` when no
    episode was auto-played - the caller reopens its own picker, exactly
    as if this function had never run - or `(video, pairs)` for the LAST
    episode that was auto-played: the picker must reopen for THAT
    episode, since the user just watched it and a picker for the episode
    they started from would replay it under the wrong progress key.
    Returns `False` the moment a `monitor.waitForAbort()` fires anywhere
    in the chain (Kodi shutting down) - the caller must return False
    immediately instead, reopening nothing, same as every other abort
    check in this module.

    `outro` is the `OutroBinge` of the episode the caller just waited out:
    when its countdown already ran and was confirmed at the credits (the
    wait stopped the player for it), its prepared streams are played at once
    and no second countdown is shown for that episode."""
    if stype != 'series' or video_id is None or not meta:
        return None

    import xbmc

    from lib.ui.compat import log, setting_bool, setting_int
    from lib.ui.player import play_direct

    if not setting_bool(_BINGE_ENABLE_SETTING, True):
        return None

    show_name = meta.get('name') or meta.get('id') or ''
    current_video_id = video_id
    last_played = None
    binge_group = (played_info or {}).get('binge_group')
    countdown_seconds = setting_int(
        _BINGE_COUNTDOWN_SETTING, _BINGE_COUNTDOWN_DEFAULT_SECONDS, minimum=_BINGE_COUNTDOWN_MIN_SECONDS,
    )

    try:
        while True:
            candidate = next_video(meta, current_video_id)
            if candidate is None:
                return last_played

            if outro is not None and outro.confirmed and outro.candidate.get('id') == candidate.get('id'):
                # The countdown already ran, at the credits.
                next_pairs, picked_info, picked_stream = outro.prepared
            else:
                # With nothing playable the chain stops and the picker opens,
                # whose "hidden" status line says why.
                prepared = _prepare_next_episode(stype, candidate, meta, binge_group)
                if prepared is None:
                    return last_played
                next_pairs, picked_info, picked_stream = prepared

                countdown = _binge_countdown(_binge_label(candidate), countdown_seconds)
                if countdown is None:
                    return last_played
                if countdown is False:
                    return False

            item_meta = _binge_item_meta(show_name, candidate, art, poster, meta)
            watcher = new_playback_end_watcher()
            if not play_direct(
                picked_stream, stype, candidate.get('id'), item_meta=item_meta,
                on_ready=close_windows_for_playback,
                video_id=candidate.get('id'), on_resume=_remember_resume(watcher),
            ):
                return last_played
            last_played = (candidate, next_pairs)
            log('streamswindow: binge-watching auto-played %r' % candidate.get('id'), xbmc.LOGINFO)

            outro = _new_outro_binge(stype, meta, None, candidate.get('id'), picked_info.get('binge_group'))
            proceed, ended_naturally = _wait_for_playback_end(player=watcher, outro=outro)
            if not proceed:
                end_player_phase()
                return False
            if not ended_naturally and getattr(watcher, 'stalled_at', None) is None:
                # The user stopped this auto-played episode instead of
                # letting it end - stop the chain here, exactly like any
                # other "nothing left to binge into" case above.
                end_player_phase()
                return last_played
            if xbmc.Monitor().waitForAbort(_REOPEN_SETTLE_SECONDS):
                end_player_phase()
                return False
            # Player gone and queue drained: the next episode's countdown is
            # a Rivulet screen again (see uicommon's "UI phases" notes).
            end_player_phase()
            # A stalled episode is replayed, never skipped past; a recovery
            # that gives up stops the chain like a stop does.
            proceed, ended_naturally = _recover_stalled_playback(
                watcher, ended_naturally,
                _stall_replay(picked_stream, stype, candidate.get('id'), item_meta, candidate.get('id')),
            )
            if not proceed:
                return False
            if not ended_naturally:
                return last_played

            current_video_id = candidate.get('id')
            binge_group = picked_info.get('binge_group')
    except Exception as exc:  # noqa: BLE001 - a binge-chain hiccup must fall back to the picker, never crash open_streams()
        end_player_phase()
        log('streamswindow: binge-watching failed: %r (falling back to the picker)' % (exc,), xbmc.LOGWARNING)
        return last_played


class _PickerFeed:
    """Bridges `open_streams()`'s background fan-out thread to whichever
    `StreamsWindow` it opens once the first addon answers - buffering
    batches under a lock until `attach()` hands them to a live window's
    `add_pairs()`/`set_loading()`, so nothing a worker delivers in the
    narrow window between "decided to open" and "window fully attached"
    is ever dropped. `stop()` makes every later `add()` a silent no-op,
    the same contract `StreamsWindow.add_pairs()` itself has once
    closed - see `open_streams()` for when each is called."""

    def __init__(self):
        self._lock = threading.Lock()
        self._buffered = []
        self._window = None
        self._done = False
        self._stopped = False

    def add(self, pairs):
        with self._lock:
            if self._stopped:
                return
            if self._window is None:
                self._buffered.append(list(pairs))
                return
            window = self._window
        window.add_pairs(pairs)

    def mark_done(self):
        """Every addon has now answered - flip the live window's status
        line off, or remember to for whichever window `attach()` next."""
        with self._lock:
            self._done = True
            window = None if self._stopped else self._window
        if window is not None:
            window.set_loading(False)

    def attach(self, window):
        """Flush anything buffered onto `window`, then route every
        subsequent `add()` straight there. Returns True if the fan-out
        was still outstanding at attach time - the caller's initial
        `set_loading()` state."""
        with self._lock:
            if self._stopped:
                return False
            buffered, self._buffered = self._buffered, []
            self._window = window
            still_loading = not self._done
        for batch in buffered:
            window.add_pairs(batch)
        return still_loading

    def stop(self):
        """Nothing may deliver to (or even buffer for) a window again -
        called once the first picker this feeds has closed for good
        (backed out, or handed off to playback); see `open_streams()`'s
        "MUST continue with the accumulated pairs" contract."""
        with self._lock:
            self._stopped = True
            self._window = None
            self._buffered = []


def live_play_choice(pairs):
    """What a one-click open of a live channel does with the streams found:
    ``'none'`` (nothing: tell the viewer), ``'play'`` (exactly one: there is
    nothing to choose between) or ``'pick'`` (several: the sources page).

    stremio-core's live items open straight on their stream list instead
    of a detail page (a channel has no synopsis worth a screen), and the
    official apps play when the add-ons offer a single source. The count
    is of every `(info, stream)` pair every add-on answered, after all of
    them answered: deciding on the first answer alone would play a
    channel one slow add-on offers a better source of.
    """
    if not pairs:
        return 'none'
    return 'play' if len(pairs) == 1 else 'pick'


def open_live(stype, sid, poster=None, heading='', art=None, meta=None):
    """Open a live channel in one click: no detail page. Always returns
    False, like `open_streams()`.

    The streams of every add-on are gathered under the spinner
    (`_fetch_stream_pairs`, which does no IMDb lookup: a channel id is the
    add-on's own), then `live_play_choice` decides. One stream plays at
    once, through the same hand-off the picker and the binge chain use
    (`play_direct(on_ready=close_windows_for_playback)`), and the screens
    that were closed for the player come back when it ends
    (`_wait_for_playback_end`, the settle pause, `end_player_phase`).
    Several streams open the sources page on those same answers
    (`open_streams(prefetched=...)`), none notifies "no streams" (#30030).
    `video_id` is the channel id: a live item has no episodes, and the
    player's live context (`lib.ui.player._record_now_playing`) keys on it.
    """
    import xbmc

    from lib.ui.compat import L, log, notify
    from lib.ui.player import play_direct

    pairs, cancelled = _gather_stream_pairs(stype, sid, meta)
    if cancelled:
        # Back on the spinner: the pairs are only the early answers. Neither
        # play one of them nor claim there are no streams.
        return False
    choice = live_play_choice(pairs)
    if choice == 'none':
        log('streamswindow: no streams for live %s/%s' % (stype, sid), xbmc.LOGINFO)
        notify(L(30030))
        return False
    if choice == 'pick':
        return open_streams(
            stype, sid, poster=poster, heading=heading, art=art, meta=meta, video_id=sid, prefetched=pairs,
        )
    item_meta = {}
    label = escape_label(heading or (meta or {}).get('name') or '')
    if label:
        item_meta['label'] = label
    art = art or ({'poster': poster} if poster else None)
    if art:
        item_meta['art'] = art
    if meta:
        item_meta['meta'] = meta
    watcher = new_playback_end_watcher()
    _info, stream = pairs[0]
    if not play_direct(
        stream, stype, sid, item_meta=item_meta, on_ready=close_windows_for_playback, video_id=sid,
    ):
        return False  # resolution failed and was notified; nothing was closed
    proceed, _ended_naturally = _wait_for_playback_end(player=watcher)
    if proceed:
        xbmc.Monitor().waitForAbort(_REOPEN_SETTLE_SECONDS)  # let the queued GUI work land first
    end_player_phase()
    return False


def open_streams(stype, sid, poster=None, heading='', art=None, meta=None, video_id=None, prefetched=None):
    """Fetch+sort every installed addon's streams for (stype, sid) and
    show them; a pick resolves+plays directly. `heading`/`art`/`meta` are
    forwarded to `StreamsWindow.start()` unchanged, and `video_id` (the
    id of the episode `pairs` is for, `None` for a movie or a
    context-free call) drives the binge-watching round trip below - see
    the module docstring for both.

    `prefetched` is a list of `(info, stream)` pairs a caller already
    gathered (`open_live()` asks every add-on once to decide between
    playing and picking): the picker then opens on them at once, with no
    second IMDb lookup, fan-out or spinner, and nothing left streaming in.

    Every installed addon is queried CONCURRENTLY, and the picker opens
    as soon as the FIRST one answers with anything - the rest stream in
    live onto that SAME window (see the module docstring and
    `StreamsWindow.add_pairs()`/`set_loading()`) rather than blocking
    the whole picker open on whichever addon is slowest. Only that
    FIRST window gets live updates; once it closes (a pick, or the user
    backing out), a `threading.Event` tells the fan-out thread to stop
    delivering, and every later reopen below works off the accumulated
    `StreamsWindow.pairs` snapshot instead.

    Once a pick plays, this reopens a fresh `StreamsWindow` over that
    SAME snapshot once playback ends (see `_wait_for_playback_end()`)
    rather than returning - see the module docstring for why this means
    the function now only ever returns False."""
    import xbmc

    from lib.ui.compat import L, log, notify

    if prefetched is None:
        if not str(sid or '').startswith('tt'):
            # Learn the IMDb id, if the meta does not carry one, before
            # choosing addons: an addon that also takes this id as it is
            # must not keep the IMDb-only ones (most stream addons) out.
            meta = _meta_with_imdb(stype, (meta or {}).get('id') or sid, meta)
            if meta is CANCELLED:
                log('streamswindow: IMDb lookup cancelled by the user', xbmc.LOGINFO)
                return False
        addons = _stream_targets(stype, sid, meta)
        if not addons:
            log('streamswindow: no enabled addon serves %s/%s streams' % (stype, sid), xbmc.LOGINFO)
            notify(L(30030))
            return False
        results = _start_stream_fetch_workers(stype, sid, addons)
        total = len(addons)
    else:
        results, total = queue.Queue(), 0
    pairs = []
    failures = []
    # Guards `late_pairs` below - `consume_next` runs on `open_streams()`'s
    # own synchronous thread until the background fan-out thread (started
    # below as `drain_remaining`) takes over; both may otherwise call it
    # concurrently with the moment `pairs`/`win.pairs` are read out at the
    # live->snapshot transition further down. See the "accumulated
    # snapshot" contract in that transition's own comment for why every
    # addon answer must be captured under this lock, never appended
    # straight onto a variable the main thread can rebind out from under it.
    pairs_lock = threading.Lock()
    late_pairs = list(prefetched or [])
    consume_next = _StreamAnswerConsumer(results, total, late_pairs, failures, lock=pairs_lock)

    canceled = False
    if prefetched is not None:
        pairs = list(late_pairs)
    else:
        with busy_dialog(L(30033)) as dialog:
            while not pairs:
                if dialog.iscanceled():
                    break
                result = consume_next(dialog.iscanceled)
                if result is None:
                    break
                addon_name, _addon_pairs = result
                with pairs_lock:
                    pairs = list(late_pairs)
                dialog.update(int(consume_next.consumed * 100 / total), L(30187) % addon_name)
            canceled = dialog.iscanceled()

    if not pairs:
        if failures:
            log('streamswindow: %s' % _summarize_addon_failures(failures), xbmc.LOGWARNING)
        if canceled:
            # The user pressed Back on the spinner: that is "go back", not
            # "nothing was found" - no notification, just return to the
            # screen they came from.
            log('streamswindow: stream lookup cancelled by the user', xbmc.LOGINFO)
            return False
        log('streamswindow: no streams for %s/%s from %d addon(s), %d failed' % (stype, sid, total, len(failures)),
            xbmc.LOGINFO)
        notify(L(30030))
        return False

    pairs = _sort_pairs(pairs)

    feed = _PickerFeed()
    stop_event = threading.Event()

    def drain_remaining():
        try:
            while True:
                result = consume_next()
                if result is None:
                    break
                _addon_name, addon_pairs = result
                if addon_pairs and not stop_event.is_set():
                    feed.add(addon_pairs)
        except Exception as exc:  # noqa: BLE001 - nothing else can catch a failure on this background thread; log it as loudly as open_streams()'s own window-construction failures below, rather than let it vanish silently.
            log('streamswindow: fan-out failed: %r' % (exc,), xbmc.LOGERROR)
        finally:
            if not stop_event.is_set():
                feed.mark_done()
            if failures:
                log('streamswindow: %s' % _summarize_addon_failures(failures), xbmc.LOGWARNING)

    still_loading = consume_next.consumed < total
    if still_loading:
        threading.Thread(target=drain_remaining, daemon=True).start()
    else:
        feed.mark_done()
        if failures:
            log('streamswindow: %s' % _summarize_addon_failures(failures), xbmc.LOGWARNING)

    log('streamswindow: opening StreamsWindow (%d streams so far)' % len(pairs), xbmc.LOGINFO)
    live = True
    while True:
        win = None
        try:
            win = open_window(StreamsWindow, 'StreamsWindow.xml')
            if live:
                win.set_loading(feed.attach(win))
            played = win.start(
                pairs, stype, sid, poster=poster, heading=heading, art=art, meta=meta, video_id=video_id,
            )
        except Exception as exc:  # a skin/UI failure must surface, not vanish
            log('streamswindow: window failed to open: %r' % (exc,), xbmc.LOGERROR)
            notify(L(30032))
            if live:
                stop_event.set()
                feed.stop()
            return False
        finally:
            close_quietly(win)

        if live:
            # The live streaming phase only ever feeds the FIRST window
            # this picker opens (see the module docstring): once it has
            # closed - a pick, or the user backing out - capture
            # whatever else streamed in before that close as the new
            # `pairs` snapshot, and stop listening for more addons. Every
            # later reopen below reuses THIS SAME list unchanged - there
            # is nothing left updating it once live is False.
            #
            # Read straight off `late_pairs` (under `pairs_lock`) rather
            # than `win.pairs`: `consume_next()` may still be running on
            # `drain_remaining()`'s background thread right up to this
            # instant, and it is the only thing `late_pairs` is ever
            # mutated by - so this is the one point-in-time read that
            # can't race with it, unlike rebinding `pairs` to `win.pairs`
            # (a name/attribute a concurrent `consume_next()` call has no
            # reason to know just got swapped out from under it).
            stop_event.set()
            feed.stop()
            live = False
            with pairs_lock:
                pairs = _sort_pairs(list(late_pairs))

        if not played:
            # A pick whose play() raised after the handoff began never
            # reaches the wait below; never leave the phase on `player`.
            end_player_phase()
            return False

        # Playback started: wait it out, then reopen the SAME picker
        # underneath the player that just closed instead of unwinding the
        # whole custom-window stack (see the module docstring). A monitor
        # abort (Kodi shutting down) at any point below returns False
        # immediately, reopening nothing.
        #
        # The wait returns only once Kodi announced the player closed
        # (after CloseFile() returned), and the settle pause that follows
        # is spent calling into Kodi, which is what delivers - to screens
        # that still ignore input, phase `player` - anything queued while
        # the player owned the screen. Only then does the phase end and a
        # window open, so nothing opens behind a frozen GUI thread.
        played_info = win.played_pair[0] if win.played_pair else None
        outro = _new_outro_binge(stype, meta, sid, video_id, (played_info or {}).get('binge_group'))
        proceed, ended_naturally = _wait_for_playback_end(player=win.end_watcher, outro=outro)
        if not proceed:
            end_player_phase()
            return False
        if xbmc.Monitor().waitForAbort(_REOPEN_SETTLE_SECONDS):  # brief settle pause before reopening
            end_player_phase()
            return False
        end_player_phase()

        # A stall Kodi announced as an end is replayed from where it stopped
        # (_recover_stalled_playback()), never binged past; whatever it ends
        # on is then judged like any other playback.
        if win.played_pair:
            proceed, ended_naturally = _recover_stalled_playback(
                win.end_watcher, ended_naturally,
                _stall_replay(win.played_pair[1], stype, sid, win.played_item_meta, video_id),
            )
            if not proceed:
                return False

        # Binge-watching: try to auto-play straight through as many
        # consecutive "next episodes" as apply (see _try_binge_watch()'s
        # own docstring) before falling back to reopening THIS picker -
        # but only when the just-played episode ran through to its own
        # natural end; the user pressing stop must fall straight through
        # to reopening the picker, never auto-play the next episode.
        # None means nothing was auto-played (reopen as-is); False means a
        # monitor abort fired mid-chain, which must return False
        # immediately instead, reopening nothing, same as every other abort
        # check above; anything else is the last auto-played episode and its
        # sources, which the picker reopens for - not the episode the chain
        # started from.
        if ended_naturally:
            binged = _try_binge_watch(stype, meta, poster, art, video_id, played_info, outro)
            if binged is False:
                return False
            if binged:
                last_video, pairs = binged
                sid = video_id = last_video.get('id')
                heading = _binge_heading((meta or {}).get('name') or (meta or {}).get('id') or '', last_video)

        log('streamswindow: reopening StreamsWindow after playback (%d streams)' % len(pairs), xbmc.LOGINFO)
