# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Playback resolution: turn a Stremio Stream object into a Kodi-playable URL.

Kodi calls default.py -> router.run() -> here with the ADDON_HANDLE and the
base64url-decoded stream dict for action=play. This module owns the only
xbmc* calls involved in actually starting playback.
"""
import contextlib
import json
import threading
import time
from urllib.parse import urlencode

import xbmc
import xbmcgui
import xbmcplugin

from lib import livetv, scrobble
from lib.library import iso8601_utc
from lib.stremio.server import (
    UNKNOWN_FILE_IDX,
    RangeNotSatisfiableError,
    ServerClient,
    ServerError,
    UnsupportedStreamError,
    _clean_file_idx,
    _is_ftp_url,
    guess_file_idx,
    is_magnet_url,
    magnet_stream,
    normalize_info_hash,
    redact_url,
    stream_trackers,
)
from lib.stremio.streaminfo import escape_label
from lib.stremio.subtitles import collect_subtitles, filter_subtitles
from lib.stremio.watchedbitfield import sorted_video_ids
from lib.ui.binge import next_video
from lib.ui.compat import (
    ADDON,
    L,
    kodi_major_version,
    log,
    notify,
    set_video_cast,
    set_video_info,
    setting_bool,
    setting_int,
)
from lib.ui.dependencies import get_client, get_store
from lib.ui.dialogs import RivuletProgress, confirm
from lib.ui.playbackmeta import (
    extract_file_name,
    filename_from_url,
    format_hms,
    human_size,
    is_adaptive_stream,
    live_programme_lines,
    mime_for,
    parse_duration_seconds,
    parse_rating,
    parse_year,
    resolve_art,
    resume_byte_estimate,
    resume_window_start,
    sanitize_title,
    split_embedded_headers,
)
from lib.ui.uicommon import CANCELLED, _home_property, deliver_queued_input, wait_cancellable

#: Bounded (connect, read) timeouts for the pre-buffer network calls. The
#: SHORT read timeout is what makes the "Preparing stream" dialog
#: cancellable: on a stalled/dead-swarm read the socket unblocks within a
#: few seconds so the loop can recheck dialog.iscanceled(), instead of the
#: whole UI freezing for a 60s read (the original "can't cancel" bug -
#: kodi.log showed three back-to-back 60s freezes on a dead torrent). A
#: read that keeps receiving bytes resets its own clock, so this never
#: aborts a genuinely-progressing (even very slow) download.
_FRONT_TIMEOUT = (3.05, 5)
_METADATA_TIMEOUT = (3.05, 8)

#: Minimum gap between two `deliver_queued_input()` calls inside the chunk
#: loop below. Kodi hands a script its queued Back press only from inside
#: a `Monitor.waitForAbort()` call, and a pre-buffer that is receiving
#: bytes continuously never reaches the `waitForAbort()` between attempts
#: - so `dialog.iscanceled()` polled per chunk was blind until the whole
#: pre-buffer finished. A pump per chunk would cost >= 1 ms x ~1300
#: chunks; four per second is invisible and still honours Back inside
#: ~0.25 s.
_CANCEL_PUMP_SECONDS = 0.25

#: Pause between retry attempts; also the abort-poll interval.
_ATTEMPT_PAUSE_SECONDS = 2.0

#: Retry-attempt budgets before giving up. Each attempt is bounded by the
#: short timeouts above (so cancel is always seen within a few seconds);
#: these caps are just the give-up backstop for a genuinely dead swarm.
_MAX_METADATA_ATTEMPTS = 60
_MAX_FRONT_ATTEMPTS = 60

#: A pre-buffer/metadata loop that made no progress at all (no new bytes /
#: no usable server answer) for this long gives up; progress resets it.
_NO_PROGRESS_DEADLINE_SECONDS = 120.0

#: Exponential retry backoff after a failed attempt: 1, 2, 4, 8s (cap).
_BACKOFF_CAP_SECONDS = 8.0

#: After this many consecutive connection failures the server is re-checked
#: and, if gone, the loop aborts with a notification.
_MAX_CONSECUTIVE_FAILURES = 3


def _backoff_delay(failures):
    """Seconds to wait after `failures` consecutive failures: 1, 2, 4, 8 (cap)."""
    return min(_BACKOFF_CAP_SECONDS, float(2 ** max(0, failures - 1)))


#: Seconds a handed-off torrent session is watched for playback to start
#: before it is considered abandoned.
_PLAYBACK_START_WAIT_SECONDS = 90.0

#: Seconds to wait for a not-yet-reachable streaming server to come up
#: (e.g. one the background service is still launching) before giving up.
_SERVER_WAIT_ATTEMPTS = 5

#: Sleep between reachability probes while waiting for the streaming
#: server to come up (see `_wait_for_server`). Also doubles as the
#: abort-poll interval for that wait via `monitor.waitForAbort`.
_SERVER_POLL_INTERVAL_SECONDS = 1.0

#: Minimum bytes streamed from the file's FRONT (offset 0) before Kodi's
#: player can reliably probe the container header and start playback (see
#: ServerClient.iter_front's docstring in lib/stremio/server.py). Reaching
#: this floor means "safe to start", not "fully pre-buffered" - the
#: server's own readahead keeps filling ahead once playback begins, and
#: it is deliberately much smaller than the user's configured buffer_mb
#: target (a minimum of 5 MiB).
_HEADER_MIN_BYTES = 512 * 1024

#: Resuming deep into a file (`_prebuffer_torrent(resume=...)`): bytes read
#: from the front first - enough for Kodi to open the container and its index
#: before it seeks to the resume point - and the share of the buffering
#: dialog's band that read gets; the window the seek lands in gets the rest.
_RESUME_FRONT_BYTES = 2 * 1024 * 1024
_RESUME_FRONT_PERCENT_SPAN = 6

#: Clearing `_HEADER_MIN_BYTES` means the container header is readable, not
#: that the swarm can KEEP UP. Starting there on a starved torrent is what
#: produced the live failure this gate exists for: a one-peer swarm at
#: ~174 KB/s feeding 720p HEVC started at 1.2 MB of a 20 MB target, starved
#: within seconds, and left Kodi's reader thread stuck in a curl reconnect.
#: So an early start now also requires the swarm to be fast enough to top
#: the REST of the buffer up almost immediately - if it can do that, it is
#: comfortably faster than playback drains it, which is the property that
#: actually matters. A slow swarm keeps filling toward the real target
#: instead, with the dialog showing live speed/peers so the user can cancel
#: and pick a healthier source.
_EARLY_START_ETA_SECONDS = 10

#: Upper bound on that extra filling, so a slow-but-alive swarm still starts
#: rather than sitting in the dialog forever. Once this much time has gone
#: into the buffering loop, whatever cleared the header floor is played.
_TARGET_WAIT_SECONDS = 45

#: Upper bound on how long the keep-alive pin (`_KeepAlivePin`) is allowed
#: to keep a background streaming request open on the torrent's URL after
#: pre-buffer decides to start - it exists to hold rivulet-engine's
#: piece priority on this file while Kodi's player is still opening/
#: probing the URL, not to babysit playback forever, so it always gives
#: up by this deadline even if Kodi never reports playback started.
_KEEPALIVE_MAX_SECONDS = 60.0

#: How often the pin re-checks `xbmc.Player().isPlayingVideo()` (and, when
#: a front read yields nothing to advance on, backs off) while held open.
_KEEPALIVE_POLL_SECONDS = 1.0

#: Bounded read rate for the pin's background GET: it exists to keep the
#: file's pieces prioritized server-side, not to race the real player for
#: bandwidth once handoff is imminent - so every chunk is followed by a
#: short sleep (interruptible by stop/abort) capping throughput well
#: below any real playback bitrate. Same 16 KiB chunk_size as the
#: pre-buffer loop, for the same IncompleteRead-loss reason (see
#: `ServerClient.iter_front`'s docstring).
_KEEPALIVE_CHUNK_SIZE = 16384
_KEEPALIVE_SLEEP_SECONDS = 0.25

#: How far past the pin's current offset each of its front reads asks
#: for - just needs to comfortably outlast what `_KEEPALIVE_MAX_SECONDS`
#: at the bounded rate above can consume, so the connection is never
#: starved for want_bytes headroom before the timer/abort/playback-
#: started check ends it.
_KEEPALIVE_WINDOW_BYTES = 8 * 1024 * 1024

#: While a torrent session's video plays (paused counts), its engine stats are
#: polled this often: rivulet-engine drops a stream whose client stopped reading
#: for 1 h (a paused player) and then evicts a torrent with no open reader and
#: no access for 5 min, deleting its downloaded pieces. The per-torrent stats
#: request counts as use (stremio-core's player polls it the same way while a
#: torrent is open), so one a minute keeps a long pause from costing the
#: download.
_ENGINE_USE_POLL_SECONDS = 60.0

#: Client timeout of that stats request - short, so the watcher never sits in
#: it past a Kodi shutdown.
_ENGINE_STATS_TIMEOUT = 3

#: After playback stops, the torrent session is kept this long before it is
#: released: a stall recovery or a re-pick of the same episode replays the
#: torrent at once, and removing the engine first made that a cold start
#: (everything downloaded gone).
_SESSION_GRACE_SECONDS = 120.0

#: Feasibility warning: if the swarm's measured download speed during
#: buffering falls below this fraction of the file's own average bitrate
#: (file size / runtime), the source is unlikely to keep up with
#: playback once it starts - see `_feasibility_warning_needed()`.
_FEASIBILITY_SPEED_FACTOR = 0.7

#: RivuletProgress percent bands for the staged "Preparing stream" dialog
#: `_resolve_playable_item` owns (created once, threaded through every
#: helper below). Order matches the real stage order so the whole
#: progression reads as monotonic forward motion: connect -> resolve ->
#: metadata -> engine warm -> buffer. Buffering gets the lion's share
#: (40-100%) since it is the only stage with a real, user-meaningful
#: ratio (bytes obtained so far / target); the others are coarse "still
#: working" ticks with no true fraction to report.
_CONNECT_PERCENT_MAX = 10
_RESOLVE_PERCENT = 15
_METADATA_PERCENT_BASE = 20
_METADATA_PERCENT_SPAN = 15  # 20-35%
_ENGINE_WARM_PERCENT = 38
_BUFFER_PERCENT_BASE = 40
_BUFFER_PERCENT_SPAN = 60  # 40-100%

#: Shown while the dialog waits on subtitle addons (`_await_subtitles`):
#: the stream itself is ready by then.
_SUBTITLE_PERCENT = 100

#: How long the "Preparing stream" dialog keeps waiting, once the stream is
#: ready, for subtitle addons that are still answering (see `_SubtitleFetch`).
#: The lookup starts with preparation, so a torrent's pre-buffer time is
#: already behind it; this only bounds what is left over.
_SUBTITLE_GRACE_SECONDS = 8.0

#: Cancel/abort poll interval during that wait.
_SUBTITLE_POLL_SECONDS = 0.2

# Stream source kinds that require the local streaming server to produce a
# playable URL at all (see stremio-protocol-spec.md gotcha #3).
_SERVER_DEPENDENT_KEYS = (
    'infoHash', 'ytId', 'rarUrls', 'zipUrls', '7zipUrls',
    'tarUrls', 'tgzUrls', 'nzbUrl', 'nzbUrls',
)


def _server_client():
    base_url = ADDON.getSetting('server_url') or 'http://127.0.0.1:11470'
    return ServerClient(base_url)


#: Resume-prompt progress band (percent of duration already watched):
#: below RESUME_MIN_PERCENT is "barely started, not worth asking"; at/
#: above RESUME_MAX_PERCENT is "basically finished, nothing meaningful
#: left to resume".
#:
#: This is a separate decision from "is it watched?", on purpose: a title
#: counts as watched past `lib.library.WATCHED_THRESHOLD_RATIO` (70%, the
#: account's rule, and every watched verdict lives there), yet a viewer
#: stopped at 80% still has a fifth of it to resume into. Do not align the
#: two numbers.
RESUME_MIN_PERCENT = 1.0
RESUME_MAX_PERCENT = 95.0

#: What `_maybe_resume_point` returns when the viewer dismissed the resume
#: prompt (Back) rather than answering it: playback must not start at all,
#: unlike "Start from beginning", which plays from 0.
_RESUME_CANCELLED = object()


def _maybe_resume_point(store, stype, sid, video_id):
    """Return the cached `(position_ms, duration_ms)` to resume from if the
    user has local progress for `(stype, sid, video_id)` between
    `RESUME_MIN_PERCENT` and `RESUME_MAX_PERCENT` of duration, the
    'resume_ask' setting is on, and they answer yes to the
    `dialogs.confirm()` prompt below - else `None` (nothing
    cached, out of band, declined, or the setting is off), or
    `_RESUME_CANCELLED` when the prompt was dismissed with Back. The duration
    travels along because the torrent pre-buffer needs the pair to estimate
    where in the file the resume point is. Never raises: a broken local
    progress cache must never block playback.
    """
    if not setting_bool('resume_ask', True):
        return None
    try:
        progress = store.get_progress(stype, sid, video_id)
    except Exception as exc:  # noqa: BLE001 - a corrupt local cache must never block playback
        log('player: get_progress failed for %s/%s: %r' % (stype, sid, exc), xbmc.LOGWARNING)
        return None
    if not progress:
        return None
    position_ms = progress.get('position_ms') or 0
    duration_ms = progress.get('duration_ms') or 0
    if duration_ms <= 0 or position_ms <= 0:
        return None
    percent = (position_ms / duration_ms) * 100.0
    if percent < RESUME_MIN_PERCENT or percent > RESUME_MAX_PERCENT:
        return None
    answer = confirm(L(30172), _lfmt(30173, format_hms(position_ms / 1000.0)), L(30174), L(30175))
    if answer is None:
        return _RESUME_CANCELLED
    if not answer:
        return None
    return position_ms, duration_ms


def _content_id(sid, item_meta):
    """The id local progress is keyed on: `item_meta['meta']['id']` when
    present, else `sid`. For a series this is the show's own library id
    (`sid` passed in is the season/stream-picker id), so local resume/
    progress and the stored now-playing context stay rooted at the show,
    keyed together with the exact episode `video_id`. A movie has no
    series meta id, so it falls back to `sid`."""
    return ((item_meta or {}).get('meta') or {}).get('id') or sid


def _is_live_item(stype, item_meta):
    """Whether what is being played is a live channel: `stype` ``tv`` (the
    legacy channel type) or a meta that `lib.livetv.is_live` accepts
    (`behaviorHints.isLive`). stremio-core's player treats such an item as
    having no timeline: offset 0, never watched (src/models/player.rs)."""
    return stype == 'tv' or livetv.is_live((item_meta or {}).get('meta'))


def _live_plot_lines(meta):
    """The localized "Now: ..."/"Next: ..." lines of live channel `meta`'s
    schedule at this moment (`[]` with no schedule)."""
    try:
        region = xbmc.getRegion('time')
    except Exception:  # noqa: BLE001 - a missing region only costs the 24-hour default
        region = ''
    return live_programme_lines(
        livetv.now_next((meta or {}).get('videos'), time.time()),
        lambda text: _lfmt(30653, text),
        lambda text: _lfmt(30654, text),
        region,
    )


def _ask_resume_point(stype, sid, video_id, item_meta):
    """Prompt to resume from local progress and return the chosen
    `(position_ms, duration_ms)`, or `None` (nothing cached, out of band,
    declined, setting off, or a live channel, which has nothing to resume),
    or `_RESUME_CANCELLED` (the prompt was dismissed with Back).

    Asked BEFORE the "Preparing stream" dialog and the torrent pre-buffer
    start: the keep-alive pin's 60 s clock begins when pre-buffer ends, so
    a prompt shown afterwards ate into it and a slow answer left the
    engine without piece priority right before `Player().play()`.

    Never raises: a broken store must never block playback."""
    if _is_live_item(stype, item_meta):
        return None
    try:
        return _maybe_resume_point(get_store(), stype, _content_id(sid, item_meta), video_id)
    except Exception as exc:  # noqa: BLE001 - a broken store must never block playback
        log('player: resume lookup failed for %s/%s: %r' % (stype, sid, exc), xbmc.LOGWARNING)
        return None


def _record_now_playing(stype, sid, video_id, item_meta, resume_offset_ms, play_url=None):
    """Best-effort: persist the "now playing" context
    (`lib.store.Store.set_now_playing`, consumed by
    `lib.service_runner`'s background progress tracker) and queue the
    one-shot resume-seek offset the service's `onAVStarted` performs -
    `ListItem.setProperty('StartOffset')` is unreliable for the direct
    `xbmc.Player().play()` path this addon's custom windows use, hence an
    explicit post-start seek rather than a resume property (see
    `lib.service_runner`). `resume_offset_ms` is the position of the resume point
    (`_ask_resume_point`, or the one a stall recovery chose).

    Never raises: a broken store write must never block playback that
    has already been resolved.
    """
    try:
        store = get_store()
        meta = (item_meta or {}).get('meta') or {}
        art = (item_meta or {}).get('art') or {}
        context = {
            'type': stype,
            'id': _content_id(sid, item_meta),
            'video_id': video_id,
            'name': (item_meta or {}).get('label') or meta.get('name') or '',
            'poster': art.get('poster') or meta.get('poster'),
            'started_at': iso8601_utc(),
            # What Kodi is about to play: lets the service accept this
            # context for a slow open without accepting it for another video.
            'play_url': play_url,
        }
        if _is_live_item(stype, item_meta):
            # The service then never writes local progress or sends watched
            # for it, and records the channel as recently watched instead
            # (`lib.service_runner._RivuletPlayer`). The channel's own
            # artwork shape travels along for the Recent channels row.
            context['live'] = True
            context['posterShape'] = meta.get('posterShape')
        elif stype == 'series' and video_id and isinstance(meta.get('videos'), list):
            # What the service's final push needs and cannot look up: the
            # series' video ids (the watched bit at 70%) and the video after
            # this one (the credits advance), both upstream-shaped
            # (`library.merge_playback`, `binge.next_video`).
            context['video_ids'] = sorted_video_ids(meta['videos'])
            try:
                following = next_video(meta, video_id)
            except Exception as exc:  # noqa: BLE001 - addon-controlled metadata must not cost the context below
                # Without it only the credits advance is lost; skipping the
                # whole record would also drop the progress tracking and the
                # queued resume seek of a playback that is already resolved.
                following = None
                log('player: next episode lookup failed for %s/%s: %r' % (stype, sid, exc), xbmc.LOGWARNING)
            if following is not None and following.get('id'):
                context['next_video_id'] = following['id']
        store.set_now_playing(context)
        store.set_resume_offset_ms(resume_offset_ms)
    except Exception as exc:  # noqa: BLE001 - a broken store write must never block playback
        log('player: recording now-playing context failed for %s/%s: %r' % (stype, sid, exc), xbmc.LOGWARNING)


def _fetch_subtitle_urls(behavior_hints, stype, sid):
    """The addon subtitle URLs to attach for `stype`/`sid`, or `[]`.

    Only tracks in the user's `subs_language` are kept. Kodi reads an
    external subtitle's language from its filename, and addon subtitle
    URLs end in opaque numeric ids, so every attached track arrives with
    an empty language and Kodi's auto-selection picks arbitrarily among
    them (issue #6). A single-language list makes that pick correct;
    when nothing matches, nothing is attached and the file's own embedded
    tracks - which do carry language metadata - are left to Kodi.

    Never raises: a broken subtitle addon just means no subtitle track.
    """
    try:
        extra = []
        if 'videoSize' in behavior_hints:
            extra.append(('videoSize', str(behavior_hints['videoSize'])))
        if 'filename' in behavior_hints:
            extra.append(('filename', behavior_hints['filename']))
        subs = collect_subtitles(
            get_client(), get_store().get_enabled_addons(), stype, sid, extra=extra or None
        )
        subs = filter_subtitles(subs, ADDON.getSetting('subs_language') or 'en')
        return [sub['url'] for sub in subs[:20]]
    except Exception as exc:  # noqa: BLE001 - subtitles are a bonus, never fatal
        log('player: subtitle fetch failed for %s/%s: %r' % (stype, sid, exc), xbmc.LOGWARNING)
        return []


class _SubtitleFetch:
    """Addon subtitle lookup on a background thread, started when stream
    preparation starts so it overlaps the server resolve and the torrent
    pre-buffer instead of running after them.

    It used to run after the "Preparing stream" dialog had closed and
    before `xbmc.Player().play()`, with no bound of its own: every
    subtitle addon is asked and waited for (`collect_subtitles()`), and an
    addon trickling its answer never trips the per-read timeout. Measured
    on a live install, a cold OpenSubtitles v3 answered in 30s and an
    AIOStreams instance in 46s. For that long the stream list sat on
    screen looking idle while playback was already decided; picks made
    in that window were queued and replayed after playback started
    (kodi.log: a second "Preparing stream" for another source opened
    150ms after VideoPlayer::OpenFile, then reopened five times).

    `urls` is None until the lookup finishes, then the list (possibly
    empty) `_fetch_subtitle_urls()` returned.
    """

    def __init__(self, behavior_hints, stype, sid):
        self.urls = None
        self._done = threading.Event()
        self._args = (behavior_hints, stype, sid)

    @classmethod
    def start(cls, behavior_hints, stype, sid):
        """A running fetch, or None when addon subtitles are switched off
        (or the thread could not be started - subtitles never block play)."""
        if not setting_bool('subs_enable', True):
            return None
        fetch = cls(behavior_hints, stype, sid)
        try:
            threading.Thread(target=fetch._run, name='rivulet-subtitles', daemon=True).start()
        except Exception as exc:  # noqa: BLE001 - subtitles are a bonus, never fatal
            log('player: subtitle lookup could not start for %s/%s: %r' % (stype, sid, exc), xbmc.LOGWARNING)
            return None
        return fetch

    def _run(self):
        try:
            self.urls = _fetch_subtitle_urls(*self._args)
        finally:
            self._done.set()

    def done(self):
        return self._done.is_set()


def _await_subtitles(fetch, dialog, monitor, grace=None):
    """Give a still-running `_SubtitleFetch` up to `grace` seconds
    (`_SUBTITLE_GRACE_SECONDS` by default) more, with the "Preparing
    stream" dialog still up and saying so. Returns False only when the
    user cancels or Kodi is shutting down; running out of grace returns
    True and playback starts without the late subtitles."""
    if fetch is None or fetch.done():
        return True
    grace = _SUBTITLE_GRACE_SECONDS if grace is None else grace
    dialog.update(_SUBTITLE_PERCENT, L(30390))
    waited = 0.0
    while not fetch.done():
        if dialog.iscanceled():
            return False
        if waited >= grace:
            log(
                'player: subtitle addons still answering after a %.0fs grace - starting without them' % grace,
                xbmc.LOGINFO,
            )
            return True
        # waitForAbort() sleeps the interval (and is when Kodi delivers the
        # dialog's Back press), so the sum of intervals is the time waited.
        if monitor.waitForAbort(_SUBTITLE_POLL_SECONDS):
            return False
        waited += _SUBTITLE_POLL_SECONDS
    return True


def _lfmt(string_id, *args):
    """Format localized string `string_id` with `args`, degrading to the
    bare space-joined args when the translation is stale/empty or has
    mismatched placeholders (e.g. a hot-deployed strings.po Kodi hasn't
    reloaded yet: `'' % (1, 60)` raises TypeError). Dialog cosmetics
    must never abort stream preparation.
    """
    try:
        return L(string_id) % args
    except (TypeError, ValueError):
        return ' '.join(str(arg) for arg in args)


def _stats_line(stats):
    """Best-effort 'speed - N peers' line from a `/create` stats snapshot
    (the same shape `_await_file_idx` and the buffering loop below poll),
    or '' once there is nothing worth showing yet - a still-warming
    engine with no `peers` key, or a poll that failed and passed `None`
    through. Never raises.
    """
    peers = (stats or {}).get('peers')
    if peers is None:
        return ''
    speed = human_size((stats or {}).get('downloadSpeed') or 0)
    return _lfmt(30082, speed, peers)


def _poll_stats_best_effort(server, info_hash, trackers=None, dialog=None, monitor=None):
    """Live stats snapshot for the buffering dialog's second line - the
    SAME `/create` poll `_await_file_idx` uses for its own speed/peers
    line, reused here so a torrent already past metadata resolution still
    shows live numbers while its front is being primed. Throttled to one
    call per outer front-priming attempt (never per chunk): a fast swarm
    can yield many chunks in one attempt and this must not turn into a
    stats-server hammering loop. A failure here is purely cosmetic - the
    dialog just shows no stats line for that attempt - and must never
    break the front-priming loop itself.

    With `dialog` (the Preparing dialog) the call runs under
    `wait_cancellable()` (pumping `monitor`): the poll can block for
    `_METADATA_TIMEOUT` and a plain call parks this thread where Kodi cannot
    deliver the queued Back, so Back used to be ignored until it returned.
    Cancelled (Back, or Kodi quitting - `wait_cancellable()` reports that
    without marking the dialog) -> `CANCELLED`, which the caller must stop on
    rather than read it as missing stats and start another read; an ordinary
    failure stays None and nonfatal.
    """
    try:
        if dialog is None:
            return server.create_engine(info_hash, timeout=_METADATA_TIMEOUT, trackers=trackers)
        return wait_cancellable(
            lambda: server.create_engine(info_hash, timeout=_METADATA_TIMEOUT, trackers=trackers),
            dialog,
            monitor,
        )
    except Exception as exc:  # noqa: BLE001 - stats are a bonus, never fatal to buffering
        log('player: buffer stats poll failed for %s: %r' % (info_hash, exc), xbmc.LOGWARNING)
        return None


def _may_start_early(stats, got, target, waited, stalled=False, progressed=False, infeasible=False):
    """Whether a front read that cleared the header floor but not `target`
    may start playback anyway.

    Withholds the early start ONLY on positive evidence that the swarm is
    too slow to sustain playback - a measured speed that could not deliver
    the REMAINING buffer inside `_EARLY_START_ETA_SECONDS`. A swarm that
    can top the buffer up that fast is comfortably outrunning playback,
    which is the property that matters and needs no guess at the file's
    bitrate.

    Absent stats mean "unknown", NOT "slow": the stats poll is best-effort
    and fails on exactly the struggling servers this runs against, so an
    unknown speed keeps the previous fast-start behaviour rather than
    inventing a 45s wait from missing evidence. Only a speed the server
    actually reported can hold playback back.

    `stalled` (default False, every pre-existing caller/test unaffected)
    is True when the front-read attempt that just ran made NO progress at
    all (a timeout/zero-byte attempt) - a stronger warning sign than a
    merely-slow `downloadSpeed` figure, since that figure may just be
    stale data from before the stall. In that specific case an early
    start additionally requires `progressed` - genuine evidence (the
    aggregate downloaded-bytes counter grew since the previous attempt)
    that the swarm is still making progress somewhere, even if not on
    this file's front. Absent that evidence, a stalled attempt must not
    talk itself into starting on stale pre-stall speed data; it keeps
    buffering instead, still bounded by `_TARGET_WAIT_SECONDS` below.

    Also yes once `_TARGET_WAIT_SECONDS` of filling has gone by, so a
    slow-but-alive swarm eventually plays instead of buffering forever -
    unless `infeasible`: the latest measured speed is below the file's own
    average bitrate (`_feasibility_warning_needed`), so playback started on
    a partial buffer would drain it and leave Kodi's reader in a curl
    timeout (observed live: three time-cap starts at 7-520 KB/s, two dead
    within 45s, one "Error creating demuxer"). Such a swarm keeps filling
    toward the full target, still bounded by the attempt budget.
    """
    if waited >= _TARGET_WAIT_SECONDS and not infeasible:
        return True
    if stalled and not progressed:
        return False
    if not isinstance(stats, dict) or 'downloadSpeed' not in stats:
        # Unknown now, but an earlier attempt measured it too slow: a failed
        # poll on a struggling swarm is not evidence it recovered.
        return not infeasible
    try:
        speed = float(stats.get('downloadSpeed') or 0)
    except (TypeError, ValueError):
        return not infeasible
    if speed <= 0:
        return False
    return (target - got) / speed <= _EARLY_START_ETA_SECONDS


def _coerce_float(value):
    """`float(value)`, or None for anything that isn't cleanly numeric -
    shared by the feasibility/progress checks below, which must never
    raise on a malformed or missing stats field."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _stats_file_length(stats, file_idx):
    """Best-effort file size in bytes for `file_idx` out of a `/create`
    stats dict's `files` array (`[{'name', 'path', 'length', 'offset'},
    ...]` - see `guess_file_idx()`'s docstring in lib.stremio.server for
    the full response shape, and `lib.ui.playbackmeta.extract_file_name`
    for the sibling filename lookup this mirrors). None when `stats`/
    `files`/the entry at `file_idx`/its `length` is missing, malformed,
    or not positive - feeds the feasibility warning below, which must
    degrade to "can't judge" rather than raise or invent a size.
    """
    try:
        files = stats.get('files')
    except AttributeError:
        return None
    if not isinstance(files, list) or file_idx is None or not (0 <= file_idx < len(files)):
        return None
    entry = files[file_idx]
    length = _coerce_float(entry.get('length') if isinstance(entry, dict) else None)
    return length if length and length > 0 else None


def _required_bytes_per_second(runtime_seconds, file_length_bytes):
    """Bytes/s the swarm must sustain to deliver `file_length_bytes` over
    `runtime_seconds` of playback - the file's own average bitrate. None
    when either input is missing/non-positive: feasibility cannot be
    judged without both a runtime and a file size.
    """
    runtime_seconds = _coerce_float(runtime_seconds)
    file_length_bytes = _coerce_float(file_length_bytes)
    if not runtime_seconds or runtime_seconds <= 0 or not file_length_bytes or file_length_bytes <= 0:
        return None
    return file_length_bytes / runtime_seconds


def _feasibility_warning_needed(runtime_seconds, file_length_bytes, download_speed):
    """Whether the measured `download_speed` (bytes/s) over the buffering
    window is too slow to sustain the file's own average bitrate (see
    `_required_bytes_per_second`) by more than `_FEASIBILITY_SPEED_FACTOR`.

    Absent/non-positive/malformed inputs never warn - this is a best-
    effort heads-up, not a hard gate, and must never invent a warning
    from missing evidence (mirrors `_may_start_early`'s "absent means
    unknown, not slow" philosophy for this same swarm-speed class of
    check).
    """
    required = _required_bytes_per_second(runtime_seconds, file_length_bytes)
    if required is None:
        return False
    speed = _coerce_float(download_speed)
    if not speed or speed <= 0:
        return False
    return speed < required * _FEASIBILITY_SPEED_FACTOR


class _KeepAlivePin:
    """Background thread that keeps a streaming GET open on the torrent's
    URL after pre-buffer decides to hand off to Kodi's player, so
    rivulet-engine keeps this file's pieces prioritized while the
    player itself is still spinning up (opening the URL, probing the
    container, filling its own read-ahead) - the exact window a cold
    swarm can lose piece priority in and stall Kodi's very first read.

    Reads and discards at a bounded rate (`_KEEPALIVE_SLEEP_SECONDS`
    between `_KEEPALIVE_CHUNK_SIZE` chunks) starting from `start_byte`
    (the offset pre-buffer already reached) rather than racing the real
    player for bandwidth. Stops itself as soon as
    `is_playing()` reports True, `is_aborted()` reports True (Kodi is
    shutting down: Kodi waits on a plugin's live threads, so an unchecked
    pin would hold shutdown for up to `_KEEPALIVE_MAX_SECONDS`), after
    `_KEEPALIVE_MAX_SECONDS`, or once `stop()` is called - whichever comes
    first. `start()` never blocks the caller: it spawns a daemon thread and
    returns immediately.
    """

    def __init__(self, server, info_hash, file_idx, start_byte, is_playing, is_aborted=None):
        self._server = server
        self._info_hash = info_hash
        self._file_idx = file_idx
        self._start_byte = max(0, start_byte or 0)
        self._is_playing = is_playing
        self._is_aborted = is_aborted
        self._stop_event = threading.Event()
        self._thread = None

    @property
    def file_idx(self):
        return self._file_idx

    def start(self):
        self._thread = threading.Thread(target=self._run, name='RivuletKeepAlivePin', daemon=True)
        self._thread.start()
        return self

    def stop(self):
        """Signal the background thread to stop at its next check point -
        best-effort cleanup on abort/playback-ended; never blocks/joins."""
        self._stop_event.set()

    def _playing_now(self):
        try:
            return bool(self._is_playing())
        except Exception:  # noqa: BLE001 - a broken probe must never wedge the pin open
            return False

    def _should_stop(self):
        """True once `stop()` was called or Kodi requested abort; a broken
        abort probe counts as "not aborted" (the deadline still bounds it)."""
        if self._stop_event.is_set():
            return True
        if self._is_aborted is None:
            return False
        try:
            return bool(self._is_aborted())
        except Exception:  # noqa: BLE001 - a broken probe must never crash the pin
            return False

    def _run(self):
        deadline = time.monotonic() + _KEEPALIVE_MAX_SECONDS
        offset = self._start_byte
        try:
            while time.monotonic() < deadline and not self._should_stop():
                if self._playing_now():
                    return
                advanced = False
                try:
                    want_bytes = offset + _KEEPALIVE_WINDOW_BYTES
                    for chunk_len in self._server.iter_front(
                        self._info_hash, self._file_idx, want_bytes,
                        chunk_size=_KEEPALIVE_CHUNK_SIZE, timeout=_FRONT_TIMEOUT, start_byte=offset,
                    ):
                        offset += chunk_len
                        advanced = True
                        if self._should_stop() or time.monotonic() >= deadline or self._playing_now():
                            return
                        if self._stop_event.wait(_KEEPALIVE_SLEEP_SECONDS):
                            return
                except RangeNotSatisfiableError:
                    return  # 416: past EOF, nothing left to keep warm
                except Exception as exc:  # noqa: BLE001 - a pin read hiccup must never crash playback
                    log('player: keep-alive pin read failed for %s: %r' % (self._info_hash, exc), xbmc.LOGDEBUG)
                if not advanced and self._stop_event.wait(_KEEPALIVE_POLL_SECONDS):
                    return
        except Exception as exc:  # noqa: BLE001 - the pin is a bonus, never fatal to playback
            log('player: keep-alive pin failed for %s: %r' % (self._info_hash, exc), xbmc.LOGWARNING)


#: The torrent session currently handed off to Kodi: `(server, info_hash,
#: pin)`, set when pre-buffer succeeds, consumed by `_end_session_if()`.
_session_lock = threading.Lock()
_session = None


#: Info hashes a `_prebuffer_torrent()` is running for, with how many: the
#: engine of one is never removed by `_release_session()`. Guarded by
#: `_session_lock`.
_prebuffering = {}  # type: dict[str, int]

#: Info hashes whose `/remove` request `_release_session()` has in flight, with
#: how many. A claim of one waits (`_removal_done`) until they finish: the
#: removal's claim check and its request are two steps, and a pre-buffer that
#: claimed and began warming the torrent between them had its engine deleted
#: under it. Guarded by `_session_lock`.
_removing = {}  # type: dict[str, int]
_removal_done = threading.Condition(_session_lock)

#: Longest a claim waits for a removal of its torrent (the request itself is
#: bounded by a 2 s timeout); past it the claim proceeds, as the engine's own
#: idle eviction and the pre-buffer's re-create cover a removal stuck that long.
_REMOVAL_WAIT_SECONDS = 10.0


def _claim_prebuffer(info_hash):
    """Mark `info_hash` as being pre-buffered; pair with `_unclaim_prebuffer()`.

    Waits (bounded, `_REMOVAL_WAIT_SECONDS`) for a removal of the same torrent
    that `_release_session()` already reserved, so the pre-buffer's first
    engine request can never be followed by that removal."""
    deadline = time.monotonic() + _REMOVAL_WAIT_SECONDS
    with _session_lock:
        while _removing.get(info_hash):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            _removal_done.wait(remaining)
        _prebuffering[info_hash] = _prebuffering.get(info_hash, 0) + 1


def _unclaim_prebuffer(info_hash):
    with _session_lock:
        remaining = _prebuffering.get(info_hash, 0) - 1
        if remaining > 0:
            _prebuffering[info_hash] = remaining
        else:
            _prebuffering.pop(info_hash, None)


def _register_session(server, info_hash, pin):
    """Make `(server, info_hash, pin)` the current session.

    A session it supersedes is ended, not just un-pinned: its watcher
    exits as "superseded" without cleaning up, so the old torrent would
    otherwise stay on the engine downloading and seeding. The engine is
    left alone when the new session is the same torrent (another file, or
    a re-pick) - removing it would delete what was just pre-buffered."""
    global _session
    with _session_lock:
        previous, _session = _session, (server, info_hash, pin)
    if previous is not None and previous[2] is not pin:
        _release_session(previous, remove=previous[1] != info_hash)


def _remove_abandoned_torrent(server, info_hash):
    """End a torrent a cancelled or empty pre-buffer left on the engine,
    which no registered session will ever release. Kept when it is the
    torrent of the video still playing (a re-pick that was backed out of)."""
    with _session_lock:
        playing = _session is not None and _session[1] == info_hash
    if not playing:
        _remove_torrent(server, info_hash)


def _release_session(session, remove=True):
    """Stop `session`'s pin and, unless `remove` is False or
    `bt_keep_torrents` is on, best-effort `/{ih}/remove` the engine (short
    timeout, never raises).

    `bt_keep_torrents` skips the removal (issue #66): a user running a
    long-lived external server wants the torrent left there to seed.
    The pin still stops - it only exists to hold the stream open during
    pre-buffer and playback, not to keep the torrent alive.

    The engine is also kept while a pre-buffer of the same torrent is
    running (`_claim_prebuffer()`): a session registers only when its
    pre-buffer ENDS, so a re-pick of the episode that just stopped was still
    filling the engine when the old session's release removed it - deleting
    what the pre-buffer had downloaded, and failing it. The check and the
    reservation of the removal are one `_session_lock` hold, and a claim waits
    for a reserved removal of its torrent to finish: a pre-buffer starting
    between the check and the request could otherwise still lose its engine.
    Should a kept-for pre-buffer then not register a session, the engine's own
    idle eviction reaps the torrent."""
    server, info_hash, pin = session
    with contextlib.suppress(Exception):
        pin.stop()
    if not remove:
        return
    _remove_torrent(server, info_hash)


def _remove_torrent(server, info_hash):
    """Best-effort `/{ih}/remove` of `info_hash`, unless `bt_keep_torrents`
    is on or a pre-buffer of it is running - see `_release_session()`."""
    if setting_bool('bt_keep_torrents', False):
        log('player: keeping torrent %s on the server (bt_keep_torrents)' % info_hash, xbmc.LOGINFO)
        return
    # The claim check and the reservation of the removal are ONE lock hold: a
    # pre-buffer that claims first keeps the engine, one that claims after
    # waits in `_claim_prebuffer()` until the request below is done.
    with _session_lock:
        claimed = info_hash in _prebuffering
        if not claimed:
            _removing[info_hash] = _removing.get(info_hash, 0) + 1
    if claimed:
        log('player: keeping torrent %s on the server (being pre-buffered again)' % info_hash, xbmc.LOGINFO)
        return
    try:
        with contextlib.suppress(Exception):
            server.remove_engine(info_hash, timeout=2)
    finally:
        with _session_lock:
            if _removing[info_hash] > 1:
                _removing[info_hash] -= 1
            else:
                del _removing[info_hash]
            _removal_done.notify_all()


def _end_session_if(pin):
    """Playback ended (or never started): release the current session -
    but only if it is still `pin`'s. The identity
    check and the pop share one lock hold: checked apart, a session
    registered in between would be ended by the old watcher."""
    global _session
    with _session_lock:
        if _session is None or _session[2] is not pin:
            return
        current, _session = _session, None
    _release_session(current)


def _current_pin():
    with _session_lock:
        return None if _session is None else _session[2]


def _session_superseded(watched):
    with _session_lock:
        return _session is None or _session[2] is not watched


def _poll_engine_use(watched):
    """Best-effort per-torrent stats request for the current session when it
    is still `watched`: rivulet-engine counts it as use, which is what keeps
    a paused player's torrent (and its downloaded pieces) from being evicted -
    see `_ENGINE_USE_POLL_SECONDS`. Short timeout, never raises."""
    with _session_lock:
        if _session is None or _session[2] is not watched:
            return
        server, info_hash, _pin = _session
    with contextlib.suppress(Exception):
        server.torrent_stats(info_hash, getattr(watched, 'file_idx', None), timeout=_ENGINE_STATS_TIMEOUT)


def _hold_session(watched, monitor):
    """After playback stopped, wait `_SESSION_GRACE_SECONDS` before the
    session is released; True when a newer session superseded `watched`
    meanwhile (then the caller must not release anything), False when the
    grace ran out or Kodi is shutting down (release now, as before the grace
    existed - Kodi waits on the plugin's live threads)."""
    for _second in range(int(_SESSION_GRACE_SECONDS)):
        if _session_superseded(watched):
            return True
        if monitor.waitForAbort(1.0):
            return False
    return _session_superseded(watched)


def _pin_registered_since(pin_before):
    """The pin a torrent session registered since `pin_before` was the
    current one, else None: what ONE handoff (a resolve) registered, as
    opposed to a session an earlier playback left behind."""
    pin = _current_pin()
    return pin if pin is not None and pin is not pin_before else None


def _watch_playback_end(watched):
    """Spawn a daemon that waits for the just-started playback to begin and
    end, then runs `_end_session_if(watched)`. `watched` is the pin THIS
    handoff registered (`_pin_registered_since()`). No-op when it is None:
    the handoff registered no torrent session (a direct HTTP stream), and a
    watcher bound to whatever pin was still current would take over the
    grace of the previous torrent's own watcher and poll its engine for as
    long as the unrelated video plays.

    While the video plays - a paused one still does, `isPlayingVideo()` stays
    True - it polls the engine's stats for the session's torrent about every
    `_ENGINE_USE_POLL_SECONDS` (`_poll_engine_use()`), since nothing else
    touches the engine while Kodi's own reads are stopped. After playback
    stops the session is held `_SESSION_GRACE_SECONDS` (`_hold_session()`; not
    when it never started) so
    a replay of the same torrent finds its pieces still there, and the
    watcher returns without releasing when a newer session took over; a Kodi
    shutdown releases at once."""
    if watched is None:
        return

    def _run():
        try:
            monitor = xbmc.Monitor()
            player = xbmc.Player()
            started = False
            waited_s = 0.0
            playing_s = 0.0
            while not monitor.abortRequested():
                if _session_superseded(watched):
                    return  # superseded by a newer session
                if player.isPlayingVideo():
                    started = True
                    playing_s += 1.0
                    if playing_s >= _ENGINE_USE_POLL_SECONDS:
                        playing_s = 0.0
                        _poll_engine_use(watched)
                elif started or waited_s >= _PLAYBACK_START_WAIT_SECONDS:
                    if started and _hold_session(watched, monitor):
                        return
                    break
                if monitor.waitForAbort(1.0):
                    break
                waited_s += 1.0
        except Exception as exc:  # noqa: BLE001 - cleanup watcher must never be fatal
            log('player: playback watcher failed: %r' % (exc,), xbmc.LOGDEBUG)
        _end_session_if(watched)

    threading.Thread(target=_run, name='RivuletPlaybackEnd', daemon=True).start()


def _start_keepalive_pin(server, info_hash, file_idx, start_byte):
    """Spawn a `_KeepAlivePin` for the torrent pre-buffer just decided to
    start on, and return immediately - see `_KeepAlivePin`'s docstring.
    A module-level seam (like `RivuletProgress`/`confirm` used elsewhere
    in this module) so tests can monkeypatch this to a no-op instead of
    spawning a real background thread.
    """
    try:
        monitor = xbmc.Monitor()
        pin = _KeepAlivePin(
            server, info_hash, file_idx, start_byte,
            lambda: xbmc.Player().isPlayingVideo(),
            is_aborted=monitor.abortRequested,
        ).start()
        _register_session(server, info_hash, pin)
    except Exception as exc:  # noqa: BLE001 - the pin is a bonus, never fatal to playback
        log('player: keep-alive pin failed to start for %s: %r' % (info_hash, exc), xbmc.LOGWARNING)


def _await_file_idx(server, stream, info_hash, url, dialog, monitor):
    """Poll `GET /create` until rivulet-engine resolves a file index for
    streams with no fileIdx of their own, sharing the caller's `dialog`/
    `monitor` (owned by `_resolve_playable_item` for the whole resolve -
    see that function) so the flow stays cancellable and ticks the
    "Fetching torrent metadata…" stage (20-35%, with a live attempt
    counter and, once available, a speed/peers line).

    Live-verified gap this closes: against rivulet-engine v0.8.5,
    `/create` returns BEFORE metadata resolves and its response never
    gains `guessedFileIdx` later - only a `files` array once metadata
    lands (see `guess_file_idx()`). Older/other server builds that DO
    emit `guessedFileIdx` up front resolve on the very first iteration.

    Each poll uses a SHORT client timeout (`_METADATA_TIMEOUT`) so a
    still-warming `/create` cannot freeze the loop between cancel checks -
    a timed-out poll just re-hits the same warming engine next iteration.

    Returns `(file_idx, url, proceed, stats)`. `proceed` is False only on
    cancellation (caller must resolve False; `stats` is then irrelevant
    and always None). When the budget runs out with no usable metadata,
    `file_idx` is UNKNOWN_FILE_IDX, `proceed` is True and `stats` is
    None - the caller then falls back to "proceed without polling".
    Otherwise `stats` is the exact `/create` response `file_idx` was
    guessed from, threaded back out so the caller can recover a real
    filename (`extract_file_name`) without an extra `/create` round-trip.
    """
    # The stream's own trackers ride on every poll: this loop is the first
    # thing to name the torrent to the server, so they must join peer
    # discovery for the metadata wait itself, not only once Kodi opens the
    # final URL (see `ServerClient.create_engine`).
    trackers = stream_trackers(stream)
    failures = 0
    last_progress = time.monotonic()
    for attempt in range(_MAX_METADATA_ATTEMPTS):
        if dialog.iscanceled():
            return UNKNOWN_FILE_IDX, url, False, None

        try:
            # Cancellable: a plain call parks this thread for up to the poll's
            # timeout where Kodi cannot deliver the queued Back.
            stats = wait_cancellable(
                lambda: server.create_engine(info_hash, timeout=_METADATA_TIMEOUT, trackers=trackers),
                dialog,
                monitor,
            )
            if stats is CANCELLED:
                return UNKNOWN_FILE_IDX, url, False, None
            failures = 0
            last_progress = time.monotonic()
        except Exception as exc:  # noqa: BLE001 - a slow/failed poll just means "try again"
            log('player: metadata poll failed for %s: %r' % (info_hash, exc), xbmc.LOGWARNING)
            stats = None
            failures += 1
            if failures >= _MAX_CONSECUTIVE_FAILURES and not server.is_available():
                log('player: server unreachable during metadata wait for %s' % info_hash, xbmc.LOGWARNING)
                notify(L(30031))
                return UNKNOWN_FILE_IDX, url, False, None

        idx = guess_file_idx(stats)
        if idx is not None:
            rebuilt = server.torrent_url(stream['infoHash'], idx, trackers)
            return idx, rebuilt, True, stats

        percent = min(_METADATA_PERCENT_BASE + _METADATA_PERCENT_SPAN, _METADATA_PERCENT_BASE + attempt)
        dialog.update(
            percent, L(30088),
            attempt=_lfmt(30090, attempt + 1, _MAX_METADATA_ATTEMPTS),
            stats=_stats_line(stats),
        )

        if time.monotonic() - last_progress >= _NO_PROGRESS_DEADLINE_SECONDS:
            break

        if monitor.waitForAbort(_backoff_delay(failures) if failures else 1.0):
            return UNKNOWN_FILE_IDX, url, False, None

    return UNKNOWN_FILE_IDX, url, True, None


#: Outcomes of `_PrebufferFill.run()`: enough was buffered to start (the target
#: was read, the file ended, the swarm is fast enough to start early or the
#: budget ran out past the header floor); the user cancelled or the server went
#: away (the caller resolves False); the budget ran out below the floor.
_FILL_READY = 'ready'
_FILL_STOPPED = 'stopped'
_FILL_EMPTY = 'empty'


class _PrebufferFill:
    """The pre-buffer's readiness loop for one byte window of one torrent
    file: `run(base, size, ...)` reads `[base, base + size)` and returns
    `(status, got)` - see the `_FILL_*` outcomes, `got` being the bytes obtained
    from `base`. `_prebuffer_torrent()` runs it over the front, or over the
    front and then the window around a resume point.

    Streams the file directly rather than trusting aggregate download stats,
    which can report megabytes "buffered" from out-of-order pieces while the
    wanted bytes are still missing (the live CURLE_PARTIAL_FILE / "error
    probing input format" bug). Short per-read timeout keeps the dialog
    cancellable; a genuinely dead swarm fails honestly after the budget
    rather than hanging or handing Kodi a doomed URL. The feasibility warning
    is shown at most once across every `run()`."""

    def __init__(self, server, info_hash, file_idx, trackers, dialog, monitor, runtime_seconds,
                 file_length_bytes):
        self.server = server
        self.info_hash = info_hash
        self.file_idx = file_idx
        self.trackers = trackers
        self.dialog = dialog
        self.monitor = monitor
        self.runtime_seconds = runtime_seconds
        self.file_length_bytes = file_length_bytes
        self.feasibility_warned = False
        #: Latest measured-speed verdict from `_feasibility_warning_needed`;
        #: kept across attempts whose stats poll failed (absent ≠ fast).
        self.infeasible = False

    def _warn_if_infeasible(self, measured_speed):
        if measured_speed is not None:
            self.infeasible = _feasibility_warning_needed(
                self.runtime_seconds, self.file_length_bytes, measured_speed,
            )
        if not self.feasibility_warned and self.file_length_bytes and self.runtime_seconds and self.infeasible:
            self.feasibility_warned = True
            log(
                'player: feasibility warning for %s: runtime=%.0fs size=%d speed=%r'
                % (self.info_hash, self.runtime_seconds, self.file_length_bytes, measured_speed),
                xbmc.LOGWARNING,
            )
            notify(L(30361))

    def run(self, base, size, percent_base, percent_span, min_bytes=_HEADER_MIN_BYTES):
        """Buffer `size` bytes from byte `base`, ticking the dialog through
        `percent_base .. percent_base + percent_span` percent.

        `min_bytes` is how much must be in hand before an early start or a
        spent budget counts as ready (`_FILL_READY`; below it `_FILL_EMPTY`):
        the header floor for the front, more for a resume window, whose
        first bytes lie BEFORE the byte Kodi's seek will land on - a window
        that never got past them is not what the player is about to read.

        The file length is taken from the first stats snapshot that carries
        it when the caller did not know it (`file_length_bytes`)."""
        server, info_hash, dialog, monitor = self.server, self.info_hash, self.dialog, self.monitor
        # Formatted once: size never changes for the rest of this call, so
        # every per-chunk update below reuses this instead of paying
        # human_size() again per chunk (see the throttle comment below).
        size_text = human_size(size)
        # Wall clock for the whole buffering loop, used by the early-start
        # gate below to bound how long a slow swarm is allowed to keep
        # filling before playback starts on what it has.
        loop_started = time.monotonic()

        def waited():
            return time.monotonic() - loop_started

        def percent_of(done):
            return min(100, percent_base + done * percent_span // size) if size else 100

        #: Cumulative bytes obtained across every attempt so far. Each
        #: retry resumes from here via iter_front's `start_byte` (Range:
        #: bytes=<base + total_got>-<base + size - 1>) instead of restarting
        #: the read from `base`, so a stall/retry never re-downloads (or
        #: re-waits on) data already received. Monotonically
        #: non-decreasing: a chunk received in any attempt is never lost.
        total_got = 0
        failures = 0
        last_progress = time.monotonic()
        range_eof = False
        #: Aggregate downloaded-bytes counter from the previous attempt's
        #: stats poll, best-effort - used only by the stalled-attempt
        #: guard in `_may_start_early` to tell "swarm truly dead" apart
        #: from "still making progress elsewhere, just not on this window
        #: yet". None until a poll actually reports one.
        prev_downloaded = None

        for attempt in range(_MAX_FRONT_ATTEMPTS):
            if dialog.iscanceled():
                return _FILL_STOPPED, total_got

            # Best-effort live speed/peers for this attempt's updates,
            # throttled to one poll per attempt (see
            # `_poll_stats_best_effort`'s docstring). Re-checked right
            # after so a slow poll never delays the next cancel check
            # past the front-read call that follows it.
            stats = _poll_stats_best_effort(server, info_hash, self.trackers, dialog, monitor)
            if stats is CANCELLED or dialog.iscanceled():
                return _FILL_STOPPED, total_got
            stats_line = _stats_line(stats)
            if not self.file_length_bytes:
                self.file_length_bytes = _stats_file_length(stats, self.file_idx)

            measured_speed = (stats or {}).get('downloadSpeed')
            self._warn_if_infeasible(measured_speed)

            got_before_attempt = total_got
            # A 20 MB pre-buffer at 16 KB chunks is ~1300 iterations of this
            # loop. RivuletProgress already dedupes identical writes into
            # Kodi itself (measured: 324 calls instead of 20,480 for that
            # run), but building the message here - two human_size() calls
            # plus an _lfmt() lookup/format - still ran every time even when
            # the user would see no difference. Only rebuild/send when the
            # two values actually shown (the human-readable size and the
            # integer percent) have moved; iscanceled() is still polled on
            # EVERY chunk regardless, so cancel responsiveness never
            # regresses.
            last_text = None
            last_percent = None
            last_pump = time.monotonic()
            try:
                for chunk_len in server.iter_front(
                    info_hash, self.file_idx, base + size, timeout=_FRONT_TIMEOUT, start_byte=base + total_got,
                    trackers=self.trackers,
                ):
                    total_got += chunk_len
                    percent = percent_of(total_got)
                    text = human_size(total_got)
                    if text != last_text or percent != last_percent:
                        last_text, last_percent = text, percent
                        dialog.update(percent, _lfmt(30081, text, size_text), stats=stats_line)
                    now = time.monotonic()
                    if now - last_pump >= _CANCEL_PUMP_SECONDS:
                        last_pump = now
                        if deliver_queued_input(monitor):
                            return _FILL_STOPPED, total_got
                    if dialog.iscanceled():
                        return _FILL_STOPPED, total_got
                    if total_got >= size:
                        break
            except RangeNotSatisfiableError:
                # 416 is terminal: the range starts at/after EOF, so the file
                # is fully read (or empty) - retrying can never change that.
                range_eof = True
            except Exception as exc:  # noqa: BLE001 - a front-read hiccup must not brick playback
                log('player: front read failed for %s: %r' % (info_hash, exc), xbmc.LOGWARNING)
                if total_got == got_before_attempt and isinstance(exc, ServerError):
                    failures += 1
                    if failures >= _MAX_CONSECUTIVE_FAILURES and not server.is_available():
                        log('player: server unreachable during pre-buffer for %s' % info_hash, xbmc.LOGWARNING)
                        notify(L(30031))
                        return _FILL_STOPPED, total_got

            if total_got > got_before_attempt:
                failures = 0
                last_progress = time.monotonic()

            # This attempt's own stall boundary: no new bytes at all,
            # whether from a timeout, an exception, or a zero-chunk
            # response - see `_may_start_early`'s `stalled` parameter.
            stalled = total_got == got_before_attempt
            downloaded_now = _coerce_float((stats or {}).get('downloaded'))
            progressed = (
                downloaded_now is not None
                and prev_downloaded is not None
                and downloaded_now > prev_downloaded
            )
            if downloaded_now is not None:
                prev_downloaded = downloaded_now

            if total_got >= size or (range_eof and total_got > 0):
                log(
                    'player: pre-buffer complete for %s: buffered=%d target=%d'
                    % (info_hash, total_got, size),
                    xbmc.LOGINFO,
                )
                return _FILL_READY, total_got

            if total_got >= min_bytes and _may_start_early(
                stats, total_got, size, waited(), stalled=stalled, progressed=progressed,
                infeasible=self.infeasible,
            ):
                log(
                    'player: pre-buffer header floor reached, starting early for %s: '
                    'buffered=%d target=%d waited=%.1fs' % (info_hash, total_got, size, waited()),
                    xbmc.LOGINFO,
                )
                return _FILL_READY, total_got

            # About to sleep _ATTEMPT_PAUSE_SECONDS before retrying - show a
            # retrying hint so that silent pause isn't a dead-looking dialog.
            dialog.update(
                percent_of(total_got), _lfmt(30081, human_size(total_got), size_text),
                attempt=_lfmt(30090, attempt + 1, _MAX_FRONT_ATTEMPTS),
                stats=stats_line,
            )

            if range_eof or time.monotonic() - last_progress >= _NO_PROGRESS_DEADLINE_SECONDS:
                break

            pause = _backoff_delay(failures) if failures else _ATTEMPT_PAUSE_SECONDS
            if monitor.waitForAbort(pause):
                return _FILL_STOPPED, total_got

        if total_got >= min_bytes:
            # The retry budget ran out while still under target, but the
            # header is readable. Failing here would be a regression: before
            # the early-start gate this case started playback immediately, so
            # play it rather than refusing a stream that is merely slow.
            log(
                'player: pre-buffer budget spent for %s, starting on %d of %d bytes'
                % (info_hash, total_got, size),
                xbmc.LOGINFO,
            )
            return _FILL_READY, total_got
        return _FILL_EMPTY, total_got


def _resume_plan(resume, file_length_bytes, target, front_bytes):
    """`(window_start, min_bytes)` for the pre-buffer window around `resume`
    (`(position_ms, duration_ms)`), or None when there is no resume point, no
    known length, no estimate, or the window would start inside the front read.

    `min_bytes` is what the window's fill must have in hand before it may
    start early or call a spent budget a success: the bytes from its start to
    the estimated byte of the resume point, plus the header floor of margin.
    The window begins a quarter of its size BEFORE that byte, so a first read
    of a few hundred KiB is data Kodi will not touch; the seek is only warm once
    the fill got past it. Never above `target`, which is all the window holds."""
    if not resume or not file_length_bytes:
        return None
    window_start = resume_window_start(file_length_bytes, resume[0], resume[1], target)
    if window_start is None or window_start < front_bytes:
        return None
    seek_byte = resume_byte_estimate(file_length_bytes, resume[0], resume[1])
    return window_start, min(target, seek_byte - window_start + _HEADER_MIN_BYTES)


def _prebuffer_torrent(server, stream, url, dialog, monitor, item_meta=None, resume=None):
    """Warm the torrent engine and show cancellable, truthful progress
    before playback, ticking the shared `dialog` (owned/closed by
    `_resolve_playable_item` for the whole resolve, not here - see that
    function) through its engine-warm/metadata (20-38%) and buffering
    (40-100%) stages.

    Only called for torrent streams (`infoHash` present) once the server
    is already known available and the stream itself has been resolved.
    Returns `(proceed, url, filename)`: `proceed` is False when the user
    cancelled OR no usable front data could be obtained (caller must
    resolve False; `url`/`filename` are then not meaningful); `url` is
    the original url, or the rebuilt one when the server had to guess
    the file index; `filename` is the resolved torrent file's own name
    (from a `/create` stats dict this function already fetched for
    another reason - see `extract_file_name`) when one could be
    recovered, else None. ANY unexpected error degrades to `(True, url,
    None)` - a broken pre-buffer must never block playback.

    `item_meta` (optional, forwarded unchanged from `_resolve_playable_item`)
    supplies `meta.runtime` for the feasibility warning below when
    present; `None`/no `runtime` simply skips that check, exactly as
    before this parameter existed.

    `resume` (optional `(position_ms, duration_ms)`) is where playback will
    seek to right after it starts (`_resolve_playable_item`). Buffering only
    the file's front then leaves Kodi, which jumps to the resume point, reading
    a region the engine never fetched: its cache starves, its read gives up
    after 10 s and the player announces a false end of file (kodi.log
    "VideoPlayer: eof" at ~37% of a 4.26 GB file resumed at 44:16). With a
    known file length it therefore reads a small front (`_RESUME_FRONT_BYTES`,
    so Kodi can open the container), then buffers the target from a window
    just before the byte offset estimated for the resume point
    (`playbackmeta.resume_window_start()`), under the same attempt/stall/
    early-start/budget/cancel rules as the front read (`_PrebufferFill`), except
    that it only counts as ready once it got past the estimated resume byte
    (`_resume_plan()`); a window that cannot be filled that far falls back to
    starting on the front. A length the warm `/create` missed is taken from the
    first stats poll of the front read; only a length that stays unknown, or no
    `resume`, buffers just the front.

    Every successful return spawns a `_KeepAlivePin` (via
    `_start_keepalive_pin`, a monkeypatchable seam) on the exact bytes
    already obtained - the end of the resume window when there was one - so
    rivulet-engine keeps this file prioritized while Kodi's player is still
    opening/probing the URL this function hands back.

    The torrent is claimed (`_claim_prebuffer()`) for the whole call, so a
    session release racing it cannot remove the engine under it.
    """
    buffer_enable = setting_bool('buffer_enable', True)
    log(
        'player: pre-buffer entry: buffer_enable=%s fileIdx=%r' % (buffer_enable, stream.get('fileIdx')),
        xbmc.LOGINFO,
    )
    if not buffer_enable:
        return True, url, None

    # Normalize here too: the play-URL path already normalizes via
    # normalize_info_hash (server.py:148), but this pre-buffer polling
    # (create_engine/iter_front/etc.) used the raw stream value directly,
    # so a base32 or whitespace-padded infoHash (both explicitly accepted
    # by normalize_info_hash) polled the wrong URL and playback was
    # refused even though the actual play URL was fine. A value it rejects
    # (a list, garbage) is not a torrent the engine can be asked about - the
    # resolver may still have produced a direct URL for such a stream - and
    # is no key for the pre-buffer claims either: nothing to prepare, the
    # resolved URL plays as it is.
    info_hash = normalize_info_hash(stream.get('infoHash'))
    if info_hash is None:
        log('player: pre-buffer skipped, unusable infoHash %r' % (stream.get('infoHash'),), xbmc.LOGINFO)
        return True, url, None
    # Same tracker list `resolve_stream()` put into the final play URL; sent
    # on the engine warm, the stats polls and every front read below so the
    # engine has them from its very first request (pre-buffer is where a cold
    # torrent spends nearly all of its start-up time).
    trackers = stream_trackers(stream)
    _claim_prebuffer(info_hash)
    # Set when the pre-buffer ends without handing a session off (cancelled,
    # or no usable data): nothing registered will ever release the torrent.
    abandoned = False
    try:
        if dialog.iscanceled():
            return False, url, None

        # The same cleaning `resolve_stream()` applied to the play URL: a
        # string or float index is "unknown" there, so it must be here too.
        file_idx = _clean_file_idx(stream.get('fileIdx'))
        filename = None
        file_length_bytes = None
        if file_idx == UNKNOWN_FILE_IDX:
            file_idx, url, proceed, stats = _await_file_idx(server, stream, info_hash, url, dialog, monitor)
            if not proceed:
                abandoned = True
                return False, url, None
            if file_idx == UNKNOWN_FILE_IDX:
                # Metadata never arrived within budget; nothing to stream
                # the front of, so just start playback.
                notify(L(30083))
                return True, url, None
            filename = extract_file_name(stats, file_idx)
            file_length_bytes = _stats_file_length(stats, file_idx)
        else:
            # Warm the engine, but bounded: a cold /create would otherwise
            # block for its full timeout with no cancel check. The front
            # reads below drive the engine anyway, so a failed/slow warm is
            # non-fatal. Its response also doubles as the source of a real
            # filename (see `extract_file_name`) - no extra request needed.
            dialog.update(_ENGINE_WARM_PERCENT, L(30089))
            try:
                warm_stats = wait_cancellable(
                    lambda: server.create_engine(info_hash, timeout=_METADATA_TIMEOUT, trackers=trackers),
                    dialog,
                    monitor,
                )
                if warm_stats is CANCELLED:
                    abandoned = True
                    return False, url, None
                filename = extract_file_name(warm_stats, file_idx)
                file_length_bytes = _stats_file_length(warm_stats, file_idx)
            except Exception as exc:  # noqa: BLE001 - front reads drive the engine regardless
                log('player: engine warm failed for %s: %r (continuing)' % (info_hash, exc), xbmc.LOGWARNING)

        # Best-effort runtime for the feasibility warning below - a missing/
        # unparseable meta.runtime just means that check never fires,
        # exactly like a missing file_length_bytes above.
        runtime_seconds = parse_duration_seconds(((item_meta or {}).get('meta') or {}).get('runtime'))

        buffer_mb = setting_int('buffer_mb', 20, minimum=5)
        target = buffer_mb * 1024 * 1024
        # A file shorter than the target can never reach it: the first front
        # read returns the whole file, and every retry then asks for a Range
        # that starts at EOF, which the server answers with HTTP 416 (verified
        # live) - so the loop would idle until the early-start gate or the
        # `_TARGET_WAIT_SECONDS` budget let it go, and a file under
        # `_HEADER_MIN_BYTES` could never start at all. Know the size
        # (`/create` already told us) -> aim at the whole file instead.
        if file_length_bytes:
            target = min(target, int(file_length_bytes))
        log(
            'player: pre-buffer target: buffer_mb=%d target_bytes=%d' % (buffer_mb, target),
            xbmc.LOGINFO,
        )

        # Resuming deep into the file: the front is not where Kodi will read.
        # `plan` is `(window_start, min_bytes)` of the window around the
        # estimated byte offset of the resume point, None when it cannot be
        # estimated, or when the window would overlap the front anyway: the
        # plain front buffer below then covers it.
        front_bytes = min(_RESUME_FRONT_BYTES, target)
        plan = _resume_plan(resume, file_length_bytes, target, front_bytes)

        pin_at = 0
        fill = _PrebufferFill(
            server, info_hash, file_idx, trackers, dialog, monitor, runtime_seconds, file_length_bytes,
        )
        status, got = _FILL_READY, 0
        front_read = False
        if plan is None and resume and not file_length_bytes:
            # The warm /create missed the file length (it timed out without
            # blocking playback), so a resume window cannot be placed yet - but
            # the next stats poll may carry it. The small front read Kodi needs
            # first is the same read a window plan starts with and makes that
            # poll; the length it learned decides, and only a length that stays
            # unknown commits to the plain front buffer.
            status, got = fill.run(0, front_bytes, _BUFFER_PERCENT_BASE, _RESUME_FRONT_PERCENT_SPAN)
            front_read = True
            if status == _FILL_READY and fill.file_length_bytes:
                file_length_bytes = int(fill.file_length_bytes)
                target = min(target, file_length_bytes)
                front_bytes = min(front_bytes, target)
                plan = _resume_plan(resume, file_length_bytes, target, front_bytes)
        if status == _FILL_READY and plan is None:
            status, got = fill.run(0, target, _BUFFER_PERCENT_BASE, _BUFFER_PERCENT_SPAN)
            pin_at = got
        elif status == _FILL_READY:
            window_start, window_min = plan
            log(
                'player: pre-buffer resume window for %s: front=%d, window=[%d, %d) of %d bytes, '
                'ready from %d (resume %ds of %ds)' % (
                    info_hash, front_bytes, window_start, window_start + target, file_length_bytes, window_min,
                    resume[0] // 1000, resume[1] // 1000,
                ),
                xbmc.LOGINFO,
            )
            # Kodi opens the container at the front before it seeks: read just
            # enough of it, then fill the window the seek will land in.
            if not front_read:
                status, got = fill.run(0, front_bytes, _BUFFER_PERCENT_BASE, _RESUME_FRONT_PERCENT_SPAN)
            if status == _FILL_READY:
                status, got = fill.run(
                    window_start, target, _BUFFER_PERCENT_BASE + _RESUME_FRONT_PERCENT_SPAN,
                    _BUFFER_PERCENT_SPAN - _RESUME_FRONT_PERCENT_SPAN, min_bytes=window_min,
                )
                if status == _FILL_EMPTY:
                    # The front is readable, so the stream can start; Kodi's own
                    # read will wait for the window like it always did.
                    log('player: resume window of %s not reachable, starting on the front' % info_hash,
                        xbmc.LOGINFO)
                    status = _FILL_READY
                pin_at = window_start + got
        if status == _FILL_STOPPED:
            abandoned = True
            return False, url, None
        if status == _FILL_EMPTY:
            abandoned = True
            log(
                'player: pre-buffer timed out for %s after %d attempts with no usable front data'
                % (info_hash, _MAX_FRONT_ATTEMPTS),
                xbmc.LOGINFO,
            )
            notify(L(30084))
            return False, url, None
        _start_keepalive_pin(server, info_hash, file_idx, pin_at)
        return True, url, filename
    except Exception as exc:  # noqa: BLE001 - pre-buffer is a bonus, never fatal
        log('player: pre-buffer failed for %s: %r' % (stream.get('infoHash'), exc), xbmc.LOGWARNING)
        return True, url, None
    finally:
        _unclaim_prebuffer(info_hash)
        if abandoned:
            _remove_abandoned_torrent(server, info_hash)


def _wait_for_server(server, dialog, monitor):
    """Return True as soon as the streaming server answers, waiting briefly
    for a not-yet-reachable instance (e.g. one the background service is
    still launching) to come up rather than failing instantly on the first
    probe. Cancellable via the shared `dialog`/`monitor`
    `_resolve_playable_item` owns for the whole resolve (created/closed
    once there, not here); ticks the "Connecting to streaming server…"
    stage (0-10%) while it waits.
    """
    if server.is_available():
        return True
    for attempt in range(_SERVER_WAIT_ATTEMPTS):
        if dialog.iscanceled():
            return False
        percent = min(_CONNECT_PERCENT_MAX, (attempt + 1) * _CONNECT_PERCENT_MAX // _SERVER_WAIT_ATTEMPTS)
        dialog.update(percent, L(30086))
        if monitor.waitForAbort(_SERVER_POLL_INTERVAL_SECONDS):
            return False
        if server.is_available():
            return True
    return False


def _stream_plot(stream):
    """Last-resort plot text for the OSD: the stream's own parsed
    description (release name, size, seeders, provider), or '' when the
    stream yields nothing worth showing.

    Parsing here rather than accepting a pre-parsed `info` from the
    caller keeps `item_meta` a pure content-metadata contract and means
    the classical `action=play` path (which never had an `info` dict)
    benefits too. `parse_stream`/`format_plot` are pure text helpers and
    cannot raise on odd input, but a malformed stream must never cost us
    playback, so this still degrades to ''.
    """
    try:
        from lib.stremio.streaminfo import format_plot, parse_stream
        return format_plot(parse_stream(stream or {}))
    except Exception as exc:  # noqa: BLE001 - a plot is cosmetic, playback is not
        log('player: stream plot fallback failed: %r' % (exc,), xbmc.LOGWARNING)
        return ''


def _playing_identity(stype, sid, video_id, item_meta):
    """`(ids, season, episode)` of what is about to play
    (`lib.scrobble.identify`); nothing for a live channel, which is neither
    a movie nor an episode. Never raises: the metadata is the addon's, and
    knowing what plays is a bonus."""
    if _is_live_item(stype, item_meta):
        return {}, None, None
    try:
        from lib.ui.streamswindow import stream_alias
        meta = (item_meta or {}).get('meta') or {}
        playing_id = str(video_id or sid or '')
        return scrobble.identify(stype, playing_id, stream_alias(playing_id, meta), meta)
    except Exception as exc:  # noqa: BLE001 - see docstring
        log('player: identifying %s/%s failed: %r' % (stype, sid, exc), xbmc.LOGWARNING)
        return {}, None, None


def _apply_item_metadata(list_item, stream, stype, item_meta, filename, season=None, episode=None, episode_title=''):
    """Populate `list_item`'s label and video-info metadata (title, art,
    plot, year, rating, genre, duration, mediatype/tvshowtitle, cast) so
    Kodi's fullscreen OSD shows a real title and artwork instead of "Not
    available" plus the default camera placeholder - the live Defect A:
    a stream with no `behaviorHints.filename` (the common case for a
    torrent resolved to `http://host/<infoHash>/<fileIdx>`, which has no
    filename of its own) used to reach Kodi with an empty label/title
    and no art at all, even though the caller (`lib.ui.streamswindow`)
    already knew the content's real title/poster/fanart/meta - `item_meta`
    (see `_resolve_playable_item`'s docstring for its shape) is how that
    caller now forwards them. Every field is best-effort: a missing or
    malformed value is silently skipped, never raised - a metadata
    hiccup must never prevent playback.

    `cast` comes from `item_meta['meta']['cast']`, a Stremio meta's plain
    list of actor names only (Stremio supplies no roles) - see
    `compat.set_video_cast` for how it is applied across Kodi versions.

    `filename` is the release/torrent filename `_resolve_playable_item`
    already derived (`behaviorHints.filename`, or the resolved torrent
    file's own name - see `extract_file_name`): the title fallback when
    `item_meta` has no `label`, and preserved as `originaltitle` when a
    more specific `item_meta['label']` title is chosen instead, so the
    user can still see which exact release is playing.

    `season`/`episode` (None when unknown) and `episode_title` describe the
    episode being played. Kodi's episode convention is the show, the numbers
    and the episode's own title in separate fields, which is how skins draw
    them (Estuary: "S1E2: <title>") and how scrobblers read them. The
    composed "Show - S01E02 Title" label stays the ListItem's label, and is
    the title only when the numbers or the episode's title are missing.
    """
    item_meta = item_meta or {}
    meta = item_meta.get('meta') or {}

    # Everything below comes from third-party addon JSON and lands on a
    # ListItem that Kodi's fullscreen OSD and the skin render verbatim, so
    # a `[COLOR]`/`$INFO[...]` in a title, plot or genre would be
    # EVALUATED there. `escape_label()` is idempotent, so a label the
    # caller (streamswindow) already escaped passes through unchanged.
    title = escape_label(sanitize_title(
        item_meta.get('label') or filename or stream.get('title') or stream.get('name') or ''
    ))
    if title:
        list_item.setLabel(title)

    art = resolve_art(item_meta.get('art'), meta)
    if art:
        list_item.setArt(art)

    info = {'mediatype': 'episode' if stype == 'series' else 'movie'}
    show_name = escape_label(str(meta['name'])) if stype == 'series' and meta.get('name') else ''
    if season is not None and episode is not None:
        info['season'] = season
        info['episode'] = episode
        if show_name:
            title = escape_label(sanitize_title(episode_title)) or title
    if title:
        info['title'] = title

    originaltitle = escape_label(sanitize_title(filename or ''))
    if originaltitle and originaltitle != title:
        info['originaltitle'] = originaltitle

    # Kodi's fullscreen OSD info panel (Estuary's DialogSeekBar.xml renders
    # `$INFO[VideoPlayer.Tagline][CR]$INFO[VideoPlayer.Plot]` with
    # `fallback="10005"`, and Kodi string 10005 IS the literal "Not
    # available") shows that fallback whenever the playing item has no
    # plot - live-confirmed on a real device even after the title/art fix
    # above landed. Catalog previews frequently carry no `description` at
    # all, so rather than leave the panel reading "Not available", fall
    # back to the stream's own parsed description (release name, size,
    # seeders, provider) - genuinely the most useful thing to show about
    # the file actually playing.
    if _is_live_item(stype, item_meta):
        # A channel: the OSD panel shows what is on now and next (the
        # schedule is the meta's `videos`, `lib.livetv.now_next`), not the
        # stream's release line. No schedule leaves the usual fallbacks.
        lines = _live_plot_lines(meta)
        if lines:
            item_meta = dict(item_meta, plot='\n'.join(lines))
    plot = escape_label(item_meta.get('plot') or meta.get('description') or _stream_plot(stream))
    if plot:
        info['plot'] = plot

    tagline = escape_label(meta.get('tagline'))
    if tagline:
        info['plotoutline'] = tagline

    year = parse_year(meta.get('releaseInfo') or meta.get('year'))
    if year is not None and (stype != 'series' or episode is not None):
        # An episode with a year but no number is what script.trakt files as
        # a movie of that name and year (issue #174).
        info['year'] = year

    rating = parse_rating(meta.get('imdbRating'))
    if rating is not None:
        info['rating'] = rating

    genres = meta.get('genres')
    if genres:
        # A Stremio `genres` is a list, but an addon may send one bare
        # value (set_video_info()'s `_as_list` accepts both); stringify
        # first because escape_label() maps any non-str to ''.
        if not isinstance(genres, (list, tuple)):
            genres = [genres]
        genres = [g for g in (escape_label(str(g)) for g in genres) if g]
        if genres:
            info['genre'] = genres

    duration = parse_duration_seconds(meta.get('runtime'))
    if duration is not None:
        info['duration'] = duration

    if show_name:
        info['tvshowtitle'] = show_name

    set_video_info(list_item, info)
    set_video_cast(list_item, meta.get('cast'))


#: `xbmc.getCondVisibility()` addon id for the two boolean conditions
#: `_inputstream_adaptive_available()` checks below.
_ISA_ADDON_ID = 'inputstream.adaptive'


def _inputstream_adaptive_available():
    """Whether inputstream.adaptive is both installed AND enabled.

    `System.HasAddon(id)` alone stopped being a safe proxy for "usable"
    once it started returning True for a merely-installed-but-DISABLED
    addon too (Kodi 19 Matrix changed this on purpose - see
    xbmc/xbmc#16707 - so a skin could still offer to enable it); routing
    an adaptive stream at ISA while it is disabled would just fail
    playback outright. `System.AddonIsEnabled(id)` (added the same
    release) is the other half of the check. Any unexpected
    `getCondVisibility` failure degrades to "unavailable" - the existing
    non-ISA path below is always a safe fallback, never a crash.
    """
    try:
        if not xbmc.getCondVisibility('System.HasAddon(%s)' % _ISA_ADDON_ID):
            return False
        return bool(xbmc.getCondVisibility('System.AddonIsEnabled(%s)' % _ISA_ADDON_ID))
    except Exception:  # noqa: BLE001 - a broken cond-visibility call must not crash playback
        return False


def _apply_isa_properties(list_item, manifest_type, request_headers, drm=None):
    """Route `list_item` through inputstream.adaptive for an HLS/DASH
    `manifest_type` ('hls'/'mpd', from `is_adaptive_stream()`) instead of
    Kodi's ffmpeg demuxer, which routinely stalls/fails on the
    multi-variant playlists bridged Stream4Me sources serve.

    Mirrors Stream4Me's own `platformtools.play_video()`: `manifest_type`
    only below Kodi 21 (ISA infers it from 21 on), and headers in the
    property the running Kodi version actually consumes. Kodi 22 folded
    the separate `stream_headers`/`manifest_headers` properties into a
    single `common_headers` one; every earlier version needs both of the
    old ones set to the SAME urlencoded value.

    Below Kodi 22 an HLS stream also gets the headers as
    `license_key='|<headers>|'`, again copying Stream4Me: stream/manifest
    headers do not reach ISA's AES-128 key request there, and vixcloud
    answers a header-less `enc.key` GET with 403 -- observed live, the
    manifest parsed and every segment then failed to decrypt.

    `drm` (`{'type': 'com.widevine.alpha', 'license': '<url>|...'}` from
    the bridge's `behaviorHints.rivuletDrm`) sets the license properties
    instead; without them ISA rejects an encrypted stream ("Unhandled
    encrypted stream", Pluto TV's DASH).
    """
    list_item.setProperty('inputstream', 'inputstream.adaptive')
    major = kodi_major_version()
    if major < 21:
        list_item.setProperty('inputstream.adaptive.manifest_type', manifest_type)
    list_item.setMimeType('application/dash+xml' if manifest_type == 'mpd' else 'application/x-mpegURL')
    encoded = urlencode(request_headers) if request_headers else ''
    if encoded:
        if major >= 22:
            list_item.setProperty('inputstream.adaptive.common_headers', encoded)
        else:
            list_item.setProperty('inputstream.adaptive.stream_headers', encoded)
            list_item.setProperty('inputstream.adaptive.manifest_headers', encoded)
    drm = drm if isinstance(drm, dict) else {}
    if drm.get('type') and drm.get('license'):
        list_item.setProperty('inputstream.adaptive.license_type', drm['type'])
        list_item.setProperty('inputstream.adaptive.license_key', drm['license'])
    elif encoded and manifest_type == 'hls' and major < 22:
        list_item.setProperty('inputstream.adaptive.license_key', '|%s|' % encoded)


def _resolve_playable_item(stream, stype, sid, item_meta=None, video_id=None, resume=None, on_resume=None):
    """Resolve `stream` (Stremio Stream object for content `stype`/`sid`)
    to a `(url, list_item)` pair ready to hand to Kodi's player, or
    `(None, None)` on failure - a notification has already been shown
    (either here or inside `_prebuffer_torrent`) by the time this
    returns `None`.

    Owns the single "Preparing stream" `RivuletProgress` for the WHOLE
    resolve - created once here, threaded through `_wait_for_server`, the
    `resolve_stream()` call, and `_prebuffer_torrent` (which used to each
    create/close their own dialog, so a torrent stream that also had to
    wait for the server could briefly show two in a row). Every stage
    below updates this same instance and only this function ever creates
    or closes it (see the `finally` below), so a cancel raised anywhere
    inside always surfaces here as `(None, None)`.

    Shared by `play()` (the classical GetDirectory path -
    `xbmcplugin.setResolvedUrl`) and `play_direct()` (the custom-window
    path - `xbmc.Player().play()`): neither `xbmcplugin` nor an
    `ADDON_HANDLE` is touched here, only stream resolution.

    `item_meta` is the caller's own already-known content metadata: an
    optional `{'label': str, 'art': dict, 'meta': dict}`, every key
    optional (see `_apply_item_metadata`'s docstring for exactly how
    each is used). It exists to fix a live bug: `stream` alone routinely
    carries nothing usable for Kodi's fullscreen OSD - a torrent with no
    `behaviorHints.filename` resolves to a bare
    `http://host/<infoHash>/<fileIdx>` URL - so without it the OSD
    showed the title as "Not available" and the artwork as the default
    camera placeholder, even though the caller (`lib.ui.streamswindow`)
    already knew the real title/poster/fanart/meta all along. `None`/
    `{}` (the default) behaves exactly as before this parameter existed.

    `video_id` (optional) is the specific episode id actually being
    played, when the caller has one - threaded into the "now playing"
    context (`lib.store.Store.set_now_playing`) and the local progress-
    cache lookup/write key (see `_record_now_playing`).
    `None` (a movie, or a caller with no episode id of its own) behaves
    exactly as before this parameter existed.

    `resume` (optional `(position_ms, duration_ms)`) is a resume point the
    caller already chose - a stall recovery replaying from where the data ran
    out: the prompt is skipped and `position_ms` is queued as the resume
    offset. Without it the point comes from the prompt, whose answer carries
    the stored duration too. Either way the pair reaches `_prebuffer_torrent`,
    which buffers around the resume point instead of the front.

    `on_resume` (optional) is called once with the resume point this playback
    starts at - `(position_ms, duration_ms)`, or None when there is none (not
    asked, out of band, or Start Over) - before anything is resolved. A stall
    recovery needs it: the resume seek is made asynchronously after playback
    starts, so what the user chose here, not whatever progress an earlier
    playback left in the store, is the point a playback that dies before the
    seek must restart from.

    The resume prompt, if any, is asked before the dialog and the torrent
    pre-buffer start (see `_ask_resume_point`). A torrent session
    registered by pre-buffer is ended again when the resolve then fails or
    is cancelled (a Back during the subtitle wait, a ListItem error):
    nothing would ever start the watcher that normally ends it, so the
    pin would keep reading and the torrent would stay on the engine.
    """
    if resume is None:
        resume = _ask_resume_point(stype, sid, video_id, item_meta)
        if resume is _RESUME_CANCELLED:
            # Back on the prompt abandons the pick: nothing is resolved or
            # recorded, so the saved position is not overwritten from 0.
            return None, None
    if on_resume is not None:
        on_resume(resume)
    session_before = _current_pin()
    try:
        url, list_item = _build_playable_item(stream, stype, sid, item_meta, video_id, resume)
    except BaseException:
        _abandon_session(session_before)
        raise
    if list_item is None:
        _abandon_session(session_before)
        return None, None
    _record_now_playing(stype, sid, video_id, item_meta, resume[0] if resume else None, url)
    return url, list_item


def _abandon_session(session_before):
    """End a torrent session registered since `session_before` was the
    current pin. A session that was already current is left alone: it is
    a video still playing, which a failed new pick must not tear down."""
    pin = _pin_registered_since(session_before)
    if pin is not None:
        _end_session_if(pin)


def _clean_stream_fields(stream):
    """A copy of addon-controlled `stream` whose player-read fields have
    the types the code below relies on: `behaviorHints` a dict (always
    present on the result), `filename`/`title`/`name` strings,
    `proxyHeaders` a `{'request': dict}` and `rivuletDrm` a dict of
    strings. A wrongly typed value is dropped as absent: raising from here
    would escape the picker's click handler with no notification, over
    metadata that only decorates the stream."""
    stream = dict(stream or {})
    hints = stream.get('behaviorHints')
    hints = dict(hints) if isinstance(hints, dict) else {}
    if not isinstance(hints.get('filename'), str):
        hints.pop('filename', None)
    proxy = hints.get('proxyHeaders')
    request = proxy.get('request') if isinstance(proxy, dict) else None
    if isinstance(request, dict):
        hints['proxyHeaders'] = {'request': request}
    else:
        hints.pop('proxyHeaders', None)
    drm = hints.get('rivuletDrm')
    if not (isinstance(drm, dict) and isinstance(drm.get('type'), str) and isinstance(drm.get('license'), str)):
        hints.pop('rivuletDrm', None)
    stream['behaviorHints'] = hints
    for key in ('title', 'name'):
        if not isinstance(stream.get(key), str):
            stream.pop(key, None)
    return stream


def _build_playable_item(stream, stype, sid, item_meta, video_id, resume=None):
    """Body of `_resolve_playable_item`: `(url, list_item)` or
    `(None, None)`, owning the "Preparing stream" dialog. `resume` is
    forwarded to the torrent pre-buffer."""
    stream = _clean_stream_fields(stream)
    behavior_hints = stream['behaviorHints']
    title = behavior_hints.get('filename') or stream.get('title') or stream.get('name') or ''

    server = _server_client()
    dialog = RivuletProgress()
    resolved_filename = None
    subtitle_fetch = None
    # `create()` registers the dialog as a transient before it shows it; a
    # raise partway must still reach the `finally`'s `close()`, or the
    # registration outlives the dialog and swallows every later Back.
    try:
        dialog.create(L(30080), title)
        # Started before anything else so the lookup overlaps the resolve and
        # the pre-buffer; awaited (bounded) below while the dialog is still up.
        subtitle_fetch = _SubtitleFetch.start(behavior_hints, stype, sid)
        monitor = xbmc.Monitor()

        raw_url = stream.get('url')
        server_url_stream = is_magnet_url(raw_url) or _is_ftp_url(raw_url)
        # `resolve_stream()` prefers `url` over every other source, so a plain
        # url (debrid links often carry their `infoHash` as metadata) is
        # played as it is: no engine to wait for, no swarm to join.
        plain_url = bool(raw_url) and not server_url_stream
        server_dependent = server_url_stream or (
            not plain_url and any(key in stream for key in _SERVER_DEPENDENT_KEYS)
        )
        if server_dependent and not _wait_for_server(server, dialog, monitor):
            notify(L(30031))
            return None, None

        dialog.update(_RESOLVE_PERCENT, L(30087))
        try:
            url = server.resolve_stream(stream)
        except UnsupportedStreamError as exc:
            # A known limitation (externalUrl/playerFrameUrl streams can
            # only be opened by the Stremio app itself) OR a rejected
            # direct-url scheme (lib.stremio.server._DIRECT_URL_SCHEMES -
            # e.g. a malicious addon smuggling a plugin:/script:/special:/
            # file: url) - either way not a fault. LOGINFO, and a message
            # telling the user WHY instead of the generic "no playable
            # stream" one below - raised, and this early return happens,
            # strictly before any metadata/ListItem construction below.
            log('player: unsupported stream for %s/%s: %s' % (stype, sid, redact_url(str(exc))), xbmc.LOGINFO)
            notify(L(30160))
            return None, None
        except Exception as exc:  # noqa: BLE001 - a broken server response must not crash Kodi
            log('player: resolve_stream failed for %s/%s: %s' % (stype, sid, redact_url(repr(exc))), xbmc.LOGERROR)
            url = None

        if not url:
            notify(L(30030))
            return None, None

        if dialog.iscanceled():
            return None, None

        prebuffer_stream = stream if stream.get('infoHash') and not plain_url else (
            magnet_stream(raw_url) if is_magnet_url(raw_url) else None
        )
        if prebuffer_stream:
            proceed, url, resolved_filename = _prebuffer_torrent(
                server, prebuffer_stream, url, dialog, monitor, item_meta=item_meta, resume=resume,
            )
            if not proceed:
                return None, None

        # Everything up to Player().play() happens under the dialog: once it
        # closes the stream list is live again, and a pick made there would
        # be queued and replayed after playback had already started.
        if not _await_subtitles(subtitle_fetch, dialog, monitor):
            return None, None
    finally:
        # A raising close() must never replace an exception already
        # unwinding through this try (e.g. a cancel/notify path above) -
        # best-effort cleanup only.
        with contextlib.suppress(Exception):
            dialog.close()

    request_headers = (behavior_hints.get('proxyHeaders') or {}).get('request') or {}
    # `is_adaptive_stream()` checks the bridge's own hint first (see its
    # docstring), falling back to the resolved url's own .m3u8/.mpd
    # extension - either way, only actually ROUTE through ISA when it is
    # both installed and enabled; otherwise this degrades to the
    # pre-existing direct-url path below exactly as if no hint/extension
    # had ever been seen.
    manifest_type = is_adaptive_stream(behavior_hints, url)
    use_isa = manifest_type is not None and _inputstream_adaptive_available()
    if manifest_type is not None and not use_isa:
        log(
            'player: adaptive (%s) stream for %s/%s but inputstream.adaptive is unavailable - '
            'falling back to direct playback' % (manifest_type, stype, sid),
            xbmc.LOGINFO,
        )
    # A resolved url may bake its own "|urlencoded=headers" (some
    # addons/resolvers do this directly). Split it back apart and merge it
    # with proxyHeaders (proxyHeaders win) on both paths: ISA reads its own
    # Properties, never a path suffix, so the headers would be lost there,
    # and on the direct path a second "|" would make Kodi parse
    # "a=b|c=d" as one garbled option.
    # A url with no proxyHeaders on the direct path is left exactly as
    # resolved: Kodi parses its own suffix fine.
    if use_isa or request_headers:
        url, embedded_headers = split_embedded_headers(url)
        request_headers = dict(embedded_headers, **request_headers)
    if not use_isa and request_headers:
        # Kodi convention: "|urlencoded=headers" appended to the path makes
        # the player send these headers with every request for that URL.
        url = '%s|%s' % (url, urlencode(request_headers))

    filename = behavior_hints.get('filename') or resolved_filename

    list_item = xbmcgui.ListItem(path=url)
    # Disable Kodi's content-type HEAD probe: it races/aborts against a
    # torrent engine that is still (re)priming a range on open/seek, which
    # is the primary cause of seek-exits-playback. setMimeType (when the
    # extension is known) gives Kodi the same information up front so the
    # probe was never needed.
    list_item.setContentLookup(False)
    if use_isa:
        _apply_isa_properties(
            list_item, manifest_type, request_headers, drm=behavior_hints.get('rivuletDrm'),
        )
    else:
        mime = mime_for(filename or filename_from_url(url))
        if mime:
            list_item.setMimeType(mime)

    ids, season, episode = _playing_identity(stype, sid, video_id, item_meta)
    video = scrobble.video_entry((item_meta or {}).get('meta'), video_id or sid)
    _apply_item_metadata(
        list_item, stream, stype, item_meta, filename,
        season=season, episode=episode, episode_title=str(video.get('title') or video.get('name') or ''),
    )

    if subtitle_fetch is not None and subtitle_fetch.urls:
        list_item.setSubtitles(subtitle_fetch.urls)

    # Always written, empty included: ids left by an earlier playback would
    # scrobble this one as that title.
    _home_property(scrobble.TRAKT_IDS_PROPERTY, json.dumps(ids) if ids else '')

    return url, list_item


def play(handle, stream, stype, sid, item_meta=None, video_id=None):
    """Resolve `stream` and hand it to Kodi via `setResolvedUrl` - the
    classical GetDirectory play path (action=play).

    `item_meta` (optional `{'label', 'art', 'meta'}`, every key optional
    - see `_resolve_playable_item`'s docstring) forwards the content
    title/artwork/meta the caller already resolved, fixing the live OSD
    bug where a stream with no filename of its own left Kodi showing
    "Not available" and the default camera placeholder. `None` (the
    default) behaves exactly as before this parameter existed.

    `video_id` (optional) is forwarded to `_resolve_playable_item()`
    unchanged - see that function's docstring.
    """
    pin_before = _current_pin()
    _url, list_item = _resolve_playable_item(stream, stype, sid, item_meta=item_meta, video_id=video_id)
    if list_item is None:
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
        return
    xbmcplugin.setResolvedUrl(handle, True, list_item)
    _watch_playback_end(_pin_registered_since(pin_before))


def play_direct(stream, stype, sid, item_meta=None, on_ready=None, video_id=None, resume=None, on_resume=None):
    """Resolve `stream` and hand it DIRECTLY to `xbmc.Player()` - the
    custom-window path (`lib.ui.streamswindow`), where there is no
    `ADDON_HANDLE`/GetDirectory call to satisfy. Returns True if
    playback was started, False on a resolution failure (already
    notified by `_resolve_playable_item`).

    `item_meta` is forwarded to `_resolve_playable_item()` unchanged -
    see `play()`'s docstring for what it fixes and why. `on_ready`, when
    given, is called with no arguments immediately before
    `xbmc.Player().play()` and ONLY once resolution actually succeeded,
    so a caller (e.g. `lib.ui.streamswindow`) can act at the exact
    moment playback is handed off rather than guessing earlier. Any
    exception it raises is logged at LOGWARNING and swallowed - a broken
    hook must never prevent playback that has already been resolved.

    `video_id`, `resume` (optional `(position_ms, duration_ms)`, set by a
    stall recovery) and `on_resume` are forwarded to `_resolve_playable_item()`
    unchanged - see that function's docstring.
    """
    pin_before = _current_pin()
    url, list_item = _resolve_playable_item(
        stream, stype, sid, item_meta=item_meta, video_id=video_id, resume=resume, on_resume=on_resume,
    )
    if list_item is None:
        return False
    if on_ready is not None:
        try:
            on_ready()
        except Exception as exc:  # noqa: BLE001 - a hook failure must never block playback
            log('player: on_ready hook failed: %r' % (exc,), xbmc.LOGWARNING)
    xbmc.Player().play(url, list_item)
    _watch_playback_end(_pin_registered_since(pin_before))
    return True
