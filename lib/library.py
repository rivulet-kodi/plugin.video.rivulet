# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Pure-Python LibraryItem construction and playback-progress merging --
Rivulet's half of what stremio-core calls the "library" ctx layer (no
``xbmc*`` imports anywhere in this module, so it is safe to unit test
with a plain ``python3`` interpreter).

Wire shape verified against stremio-core 0.71.2 (``5cddc90a``; the previous
parity baseline was ``stremio-core-web-v0.66.0``):

* ``src/types/library/library_item.rs:20-43`` (``LibraryItem`` field names
  and casing -- ``_id``/``_ctime``/``_mtime`` keep their underscore
  prefix, every other field is ``camelCase``) and ``:282-322``
  (``LibraryItemState`` -- ``timeWatched``/``timeOffset``/
  ``overallTimeWatched``/``duration`` are all MILLISECONDS; ``video_id``
  is the one field that keeps its snake_case wire name -- an explicit
  ``#[serde(rename = "video_id")]`` on an otherwise
  ``rename_all = "camelCase"`` struct). Line numbers in this module
  are 5cddc90a's; ``LibraryItem`` moved a little between 0.66 and 0.71.
* ``src/types/library/library_item.rs:234-256`` (``From<(&MetaItemPreview,
  PhantomData<E>)>`` -- the exact constructor stremio-core's own ctx
  layer uses the first time a title is watched without ever having been
  explicitly "Added to Library": ``removed``/``temp`` both start
  ``true``. See :func:`build_library_item`.
* ``src/types/library/library_item.rs:305-314`` (``state.video_id``'s doc
  comment) and ``src/models/player.rs:676-790``
  (``ActionPlayer::TimeChanged``'s handler) with ``:1448-1491``
  (``item_state_update``) and ``library_item.rs:144-153``
  (``advance_to_video``): the logic :func:`merge_playback` below follows.
  It is NOT a line-for-line port: Rivulet pushes a sample every
  ``LIBRARY_PUSH_INTERVAL_SECONDS`` instead of receiving a ``TimeChanged``
  per tick, so the steps that need a timeline (seek detection, the
  credits advance) are re-expressed on sampled data; each deviation is
  named in that function's docstring.
* ``src/unit_tests/ctx/add_to_library.rs:33`` pins the exact
  ``datastorePut`` wire body (key names, order, and ``null``/``0``/
  ``false`` defaults) that ``lib.stremio.api.StremioAPI.datastore_put``
  posts -- every dict this module builds uses that exact key order so a
  caller can hand one straight to ``datastore_put`` unmodified.

CRITICAL -- read this before touching ``state.watched`` anywhere:
``state.watched`` is a ``stremio-watched-bitfield``-encoded packed
per-episode bitfield, codec in :mod:`lib.stremio.watchedbitfield`.
It is rewritten in exactly two places: :func:`mark_watched_payload`
(every episode, when the caller passes the series' ``video_ids``) and
:func:`merge_playback` at the 70% watched flag (the one episode played,
as ``player.rs:743`` does with ``watched_bit_field.set_video``). Both
only when the caller passes the series ``video_ids`` AND the codec can
trust the existing string (parseable, anchor still in the list);
otherwise the original value is kept untouched, and a brand-new item
stays ``None``. Never synthesise or guess this field: a wrong value
silently corrupts the user's REAL Stremio library the next time any
official Stremio client reads it back.
"""
import datetime

from lib import livetv
from lib.stremio import watchedbitfield

#: Default `posterShape` for a freshly-built item. stremio-core's own
#: `PosterShape` enum defaults to `Poster` for anything else
#: (`#[default]` variant, src/types/resource/meta_item.rs:350-356).
DEFAULT_POSTER_SHAPE = 'poster'

#: Fraction of a video's `duration` that `state.timeWatched` must exceed
#: before this addon flags it "watched" (`flaggedWatched=1`, `timesWatched`
#: incremented once -- see `merge_playback`).
#:
#: This is stremio-core's own figure for the same check
#: (`WATCHED_THRESHOLD_COEF = 0.7`, src/constants.rs, consumed by the
#: `TimeChanged` arm of `src/models/player.rs`), and it has to stay equal
#: to it: the flag is what every other Stremio client reads back, so a
#: stricter value here leaves a movie stopped in its credits (70-90%)
#: watched on the official apps and unwatched everywhere Rivulet draws it
#: (issue #85). It is deliberately NOT the same number as the resume
#: prompt's `RESUME_MAX_PERCENT` (95%): that decides whether there is
#: anything left worth resuming into, this decides whether the title
#: counts as seen.
WATCHED_THRESHOLD_RATIO = 0.7

#: stremio-core's `CREDITS_THRESHOLD_COEF` (src/constants.rs:76, 5cddc90a):
#: when a playback that progressed ends with its position past this
#: fraction of the duration, `item_state_update` (player.rs:1448-1491)
#: zeroes `timeOffset` and, for a series with a next video, advances the
#: record to it (`advance_to_video`). See `merge_playback`.
CREDITS_THRESHOLD_RATIO = 0.9

#: Slack on a known credits start (`credits_reached`'s `outro_start_ms`):
#: the position of the final sample is up to a polling interval old, and a
#: crowd-sourced start is only ever accurate to about this. It makes an
#: episode easier to finish, never harder: it widens the outro rule only.
OUTRO_TOLERANCE_MS = 3000

#: `LibraryItem::advance_to_video` (library_item.rs:144-153) parks the
#: pointer on the next video with `timeOffset = 1` (a millisecond), not 0:
#: Continue Watching needs an offset above zero to list the item
#: (`is_in_continue_watching`, library_item.rs:58). It is a marker, not a
#: resume position.
ADVANCED_OFFSET_MS = 1

#: Slack on the wall-clock cap of `merge_playback`'s watched-time delta.
#: The position and the clock are read a moment apart and `getTime()` has
#: a coarse tick, so honest playback can run a hair ahead of the clock; a
#: jump past the cap by more than this is a seek.
SEEK_TOLERANCE_MS = 2000

#: Every `LibraryItemState` time field is milliseconds on the wire
#: (library_item.rs:289-300); a playback position sampled off Kodi's own
#: `xbmc.Player.getTime()`/`getTotalTime()` is seconds (float). Callers
#: doing that conversion (see `lib.service_runner`) multiply by this
#: rather than a bare magic `1000`.
MS_PER_SECOND = 1000


def iso8601_utc(dt=None):
    """Format `dt` (default: now) as upstream's `_ctime`/`_mtime`/
    `state.lastWatched` wire format -- seconds-precision ISO 8601 UTC
    with a literal 'Z' suffix, matching chrono's `DateTime<Utc>`
    Serialize impl for a timestamp with no fractional seconds (see the
    pinned `"2020-01-01T00:00:00Z"` values in
    src/unit_tests/ctx/add_to_library.rs:33). A naive `dt` (no
    tzinfo) is treated as already being UTC.
    """
    dt = dt or datetime.datetime.now(datetime.timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _default_state(now_iso):
    """A brand-new `LibraryItemState` dict, key order matching the
    pinned `datastorePut` fixture exactly (`lastWatched` first, `watched`/
    `noNotif` last) -- see the module docstring."""
    return {
        'lastWatched': now_iso,
        'timeWatched': 0,
        'timeOffset': 0,
        'overallTimeWatched': 0,
        'timesWatched': 0,
        'flaggedWatched': 0,
        'duration': 0,
        'video_id': None,
        'watched': None,
        'noNotif': False,
    }


def _behavior_hints(meta):
    """`MetaItemBehaviorHints`'s named wire fields (src/types/resource/
    meta_item.rs, `defaultVideoId`/`featuredVideoId`/`hasScheduledVideos`,
    plus `isLive` for a live item only), read off `meta['behaviorHints']`
    with upstream's own per-field defaults. Any OTHER key that dict carries
    (upstream flattens unknown keys into a separate `.other` map) is
    dropped."""
    hints = (meta or {}).get('behaviorHints')
    if not isinstance(hints, dict):
        # An addon's meta: a bool/string here is not worth an
        # `AttributeError` out of "Add to Library".
        hints = {}
    result = {
        'defaultVideoId': hints.get('defaultVideoId'),
        'featuredVideoId': hints.get('featuredVideoId'),
        'hasScheduledVideos': bool(hints.get('hasScheduledVideos', False)),
    }
    if livetv.is_live(meta):
        # `MetaItemBehaviorHints.is_live` (0.71.2, `skip_serializing_if` false):
        # written only for a live item, and RESOLVED -- the library item's
        # constructor stores `behavior_hints.is_live(&type)`, so a legacy
        # `type: "tv"` meta with no hint is recorded as live too. Without it
        # a record could not tell later that it is a channel.
        result['isLive'] = True
    return result


def build_library_item(meta, now=None):
    """Build a brand-new LibraryItem dict from a Stremio meta dict
    (`{'id', 'type', 'name', 'poster', 'posterShape', 'behaviorHints'}` --
    every key but `id` optional).

    Mirrors stremio-core's `From<(&MetaItemPreview, PhantomData<E>)>`
    (library_item.rs:234-256) field for field: `removed`/`temp` both
    start `true`. This is the SAME constructor stremio-core's own ctx
    layer uses the very first time a title is watched without ever
    having been explicitly "Added to Library" (see
    models/ctx/update_library.rs:205-220's `MetaItemMarkAsWatched`
    branch) -- it produces exactly the transient "recently watched, not
    in your library" record every official Stremio client also creates,
    never a permanent library entry (an explicit "Add to Library" action
    is what would flip `removed`/`temp` to `false` -- outside this
    module's scope).
    """
    now_iso = iso8601_utc(now)
    item = {
        '_id': meta['id'],
        'name': meta.get('name', ''),
        'type': meta.get('type', ''),
        'poster': meta.get('poster'),
        'posterShape': meta.get('posterShape') or DEFAULT_POSTER_SHAPE,
        'removed': True,
        'temp': True,
        '_ctime': now_iso,
        '_mtime': now_iso,
        'state': _default_state(now_iso),
        'behaviorHints': _behavior_hints(meta),
    }
    if livetv.is_live(meta) and not meta.get('posterShape'):
        # A channel logo with no declared shape is a square card here, not
        # the poster default: the key is left out (core reads a missing one
        # as its default and a null one as an error) so the record never
        # claims a shape the add-on did not.
        del item['posterShape']
    return item


def _resolve_video_id(item, video_id):
    """The fallback chain library_item.rs:305-314 documents for
    `state.video_id`: the actually-played episode id when given, else
    `behaviorHints.defaultVideoId`, else the item's own `_id` (a movie,
    or any meta with no separate episodes, has no other video to name)."""
    if video_id:
        return video_id
    hints = item.get('behaviorHints')
    # `behaviorHints` is the account's JSON: a bool or string there must
    # fall through to `_id`, not raise `AttributeError` out of every push.
    default_video_id = hints.get('defaultVideoId') if isinstance(hints, dict) else None
    if default_video_id and isinstance(default_video_id, str):
        return default_video_id
    return item.get('_id')


def _whole(value):
    """A wire counter/time field as an ``int``, ``0`` when it is not one.

    ``LibraryItemState``'s fields are numbers on the wire, but the record
    is an account's JSON: a string, list or ``Infinity`` there (hand-edited,
    or written by a buggy third-party client) made ``int()`` raise
    ``TypeError``/``ValueError``/``OverflowError`` inside
    :func:`merge_playback` and :func:`mark_watched_payload`, and the caller
    then dropped that playback push (or the mark) on every attempt, for as
    long as the record stayed that way. A field that is not a number counts
    as the ``0`` a missing one does, which is what the writer then
    overwrites it with. Negative is not a number of milliseconds or of
    times watched either: a ``timesWatched`` of -1 made "Mark as watched"
    write 0, so the title never read as watched.
    """
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _elapsed_since(previous_iso, now_iso):
    """Milliseconds between two wire timestamps, or ``None`` when the
    earlier one is not parseable. Never negative."""
    before, after = _normalize_iso(previous_iso), _normalize_iso(now_iso)
    if before is None or after is None:
        return None
    # `strptime` is avoided on purpose (see "Parse dates without strptime"):
    # `_normalize_iso` returns the fixed ``...Z`` form `fromisoformat` takes.
    delta = (datetime.datetime.fromisoformat(after[:-1] + '+00:00')
             - datetime.datetime.fromisoformat(before[:-1] + '+00:00'))
    return max(0, int(delta.total_seconds() * MS_PER_SECOND))


def credits_reached(position_ms, duration_ms, *, final, progressed, failed, outro_start_ms=None):
    """Whether a push finishes the playback it ends: stremio-core's
    `item_state_update` condition (player.rs:1448-1491, 5cddc90a) --
    the last push of a playback that progressed, did not fail and stopped
    past :data:`CREDITS_THRESHOLD_RATIO` of a known duration.

    Decided on the TERMINAL SAMPLE (`position_ms`/`duration_ms` of the
    final push), never on the record's `timeOffset`: that field keeps the
    furthest point ever reached (a backward seek never lowers it, see
    :func:`merge_playback` step 4), so a viewer who had been through the
    credits in an earlier session, started the episode again and stopped
    near its beginning would otherwise be read as having just finished it.
    The service also reads this after a successful push to settle the
    device's own progress row (`_RivuletPlayer._push`), which is why it is
    a function of the sample alone (and of the credits start of the same
    playback, below).

    `outro_start_ms` is the validated start of this playback's credits
    (`lib.skipsegments.trusted_outro_start_ms`: only a release-matched
    SkipDB answer, never an IntroDB one) when known. The credits have then
    been reached once the sample is within `OUTRO_TOLERANCE_MS` of it, OR
    past the ratio above, whichever comes first: a known outro can only
    make an episode easier to finish than the ratio alone, never harder.
    DEVIATION from stremio-core, which has no outro data and only the
    ratio (`CREDITS_THRESHOLD_COEF`)."""
    if not (final and progressed and not failed and duration_ms > 0):
        return False
    if position_ms > duration_ms * CREDITS_THRESHOLD_RATIO:
        return True
    return outro_start_ms is not None and position_ms >= outro_start_ms - OUTRO_TOLERANCE_MS


def credits_by_outro(position_ms, duration_ms, outro_start_ms):
    """Whether a push :func:`credits_reached` accepted owes it to the
    trusted credits start rather than to the ratio (for the log only)."""
    return outro_start_ms is not None and position_ms <= duration_ms * CREDITS_THRESHOLD_RATIO


def merge_playback(item, position_ms, duration_ms, video_id=None, now=None, *,
                   video_ids=None, next_video_id=None, elapsed_ms=None, speed=1,
                   final=False, progressed=False, failed=False, outro_start_ms=None):
    """Return a NEW LibraryItem dict (`item` is never mutated) merging
    one playback sample into `item['state']`. It follows stremio-core's
    `ActionPlayer::TimeChanged` handler (src/models/player.rs:676-790,
    5cddc90a) and `item_state_update` (:1448-1491), re-expressed for a
    sampled timeline; the deviations are listed per step:

    1. `state.lastWatched` = now.
    2. Resolve the played video id (see `_resolve_video_id`). If it
       differs from the item's CURRENT `state.video_id` (a fresh item,
       or the user moved to a different episode): fold the old video's
       `timeWatched` into `overallTimeWatched` and restart
       `timeWatched`/`flaggedWatched` at 0 for the new video.
    3. Otherwise (same video as last sample): the delta since the
       item's last known `timeOffset` -- never negative, so a backward
       seek cannot *subtract* watched time -- is added to both
       `timeWatched` and `overallTimeWatched`. DEVIATION: upstream adds
       the whole delta because it receives a `Seek` action
       (`ActionPlayer::Seek`, player.rs:~614) that moves `timeOffset`
       without touching `timeWatched`. Rivulet only sees samples, so a
       seek between two of them looks like a long stretch of playback.
       The delta is therefore capped by the wall-clock time that passed
       since the previous sample (`elapsed_ms`, times `speed`, plus
       `SEEK_TOLERANCE_MS`); a jump beyond that is a seek: `timeOffset`
       and `duration` still move (step 4), no time is added. Without
       `elapsed_ms` the previous sample is the record's own
       `lastWatched`. A resume point reached from an offset of 0 is a
       seek too, not time watched.
    4. `timeOffset`/`duration` only advance when `position_ms` is
       actually AHEAD of the stored `timeOffset` -- guards against a
       backward seek corrupting the resume position (upstream's own
       comment: "if we seek forward, time will be < time_offset [...]
       for both backward and forward seeking we expect the apps to send
       the right actions").
    5. The first time (and only the first time -- gated by
       `flaggedWatched == 0`) `timeWatched` exceeds
       `duration_ms * WATCHED_THRESHOLD_RATIO`, `flaggedWatched` flips
       to 1 and `timesWatched` increments by exactly one, and the played
       episode's bit is set in `state.watched` (player.rs:743) when
       `video_ids` (the series' ids in `watchedbitfield.sorted_video_ids`
       order) are given and the codec trusts the existing string AND the
       list keeps every mark already in it: a partial list (a metadata
       addon that omits earlier episodes) would shift or truncate the
       bitmap, and the stored string is then left byte-for-byte
       (`watchedbitfield.set_video_watched`).
    6. `if temp and timesWatched == 0: removed = True`, then
       `if removed: temp = True` (player.rs:775-779).
    7. `final` (the last push of a playback: stop, end or a video
       change): `item_state_update`. When the playback `progressed`, did
       not `fail`, the duration is known and the FINAL SAMPLE is past
       `CREDITS_THRESHOLD_RATIO` of it, or within `OUTRO_TOLERANCE_MS` of
       the playback's known credits start `outro_start_ms`
       (:func:`credits_reached`; the retained `timeOffset` of step 4 is not
       consulted), `timeOffset`
       becomes 0 and, with
       a `next_video_id` (the caller's `binge.next_video`, which is
       upstream's `MetaItem::next_video`), `advance_to_video` runs:
       `video_id` = that id, `timeWatched` folds into
       `overallTimeWatched`, `timeWatched`/`flaggedWatched` reset,
       `timeOffset` = `ADVANCED_OFFSET_MS`. DEVIATION: upstream runs it
       when the player unloads or the video changes; the final push is
       Rivulet's equivalent.

    Every other top-level field (`name`/`poster`/`behaviorHints`/...) is
    copied unchanged; only `_mtime`, `state` and, per step 6, `removed`/
    `temp` can differ in the result.

    `position_ms`/`duration_ms` are clamped to `>= 0` (a negative sample
    -- e.g. a bogus `getTime()` reading -- must never corrupt stored
    progress); an item with no prior `state` at all gets a fresh default
    one first.

    Only shallow-copies what it actually mutates -- the top-level dict
    and `state` -- rather than `copy.deepcopy`-ing the whole item (which
    can run 8-12 KB, sampled on every playback-progress tick). Every
    field this function never writes (`poster`, `behaviorHints`, and
    `state.watched` unless step 5 replaces it) is carried into the result
    BY REFERENCE, shared with `item`'s own copy of it -- safe precisely
    because nothing below ever mutates one of those shared objects in
    place.
    """
    now_iso = iso8601_utc(now)
    original_state = item.get('state')
    if isinstance(original_state, dict):
        state = dict(original_state)
    else:
        state = _default_state(now_iso)

    position_ms = max(0, int(position_ms))
    duration_ms = max(0, int(duration_ms))
    resolved_video_id = _resolve_video_id(item, video_id)
    previous_offset = _whole(state.get('timeOffset'))
    if elapsed_ms is None:
        elapsed_ms = _elapsed_since(state.get('lastWatched'), now_iso)

    state['lastWatched'] = now_iso

    if state.get('video_id') != resolved_video_id:
        state['overallTimeWatched'] = _whole(state.get('overallTimeWatched')) + _whole(state.get('timeWatched'))
        state['timeWatched'] = 0
        state['flaggedWatched'] = 0
        state['video_id'] = resolved_video_id
        # A NEW video starts its own timeline: the previous video's
        # timeOffset/duration are meaningless for it (e.g. episode 1
        # finished at 100000ms, episode 2 starts at position~0) --
        # written directly (not just the local `previous_offset` below)
        # so a call landing at EXACTLY position_ms=0 for the new video
        # still clears the stale value (the `position_ms >
        # previous_offset` guard a few lines down is a strict `>`, so a
        # merely-reset local variable would leave `state['timeOffset']`
        # itself untouched for that one boundary sample). Upstream
        # achieves the same reset via a SEPARATE explicit
        # `advance_to_video`/next-video action fired before its own
        # TimeChanged; this addon has no such separate step, so the
        # reset lives here instead.
        state['timeOffset'] = 0
        state['duration'] = 0
        previous_offset = 0
    else:
        delta = max(0, position_ms - previous_offset)
        if elapsed_ms is not None and delta > elapsed_ms * speed + SEEK_TOLERANCE_MS:
            delta = 0
        state['timeWatched'] = _whole(state.get('timeWatched')) + delta
        state['overallTimeWatched'] = _whole(state.get('overallTimeWatched')) + delta

    if position_ms > previous_offset:
        state['timeOffset'] = position_ms
        state['duration'] = duration_ms

    if not state.get('flaggedWatched') and duration_ms > 0 and state['timeWatched'] > duration_ms * WATCHED_THRESHOLD_RATIO:
        state['flaggedWatched'] = 1
        state['timesWatched'] = _whole(state.get('timesWatched')) + 1
        if video_ids:
            updated = watchedbitfield.set_video_watched(state.get('watched'), video_ids, resolved_video_id, True)
            if updated is not None:
                state['watched'] = updated

    result = dict(item)
    if result.get('temp') and _whole(state.get('timesWatched')) == 0:
        result['removed'] = True
    if result.get('removed'):
        result['temp'] = True

    if credits_reached(position_ms, duration_ms, final=final, progressed=progressed, failed=failed,
                       outro_start_ms=outro_start_ms):
        state['timeOffset'] = 0
        if next_video_id:
            state['video_id'] = next_video_id
            state['overallTimeWatched'] = _whole(state.get('overallTimeWatched')) + _whole(state.get('timeWatched'))
            state['timeWatched'] = 0
            state['flaggedWatched'] = 0
            state['timeOffset'] = ADVANCED_OFFSET_MS

    result['state'] = state
    result['_mtime'] = now_iso
    return result


def merge_live_playback(item, now=None):
    """Return a NEW LibraryItem dict (`item` is never mutated) recording
    that a live channel is being watched -- what stremio-core's player does
    for a live library item (src/models/player.rs: `TimeChanged` sets
    `lastWatched`; `item_state_update` pins `timeOffset = 0` and
    `video_id` = the channel id; `should_send_watched` is gated off for a
    live item, so nothing is ever flagged watched).

    Only `state.lastWatched`, `timeOffset`, `video_id` and the record's
    `_mtime` change. `timeWatched`/`duration`/`flaggedWatched`/
    `timesWatched`/`watched` are carried over untouched: a live stream has
    no duration to measure a watched ratio against, and any played time
    would otherwise cross the threshold at once. `lastWatched` is what
    feeds the Recent channels row (:func:`recent_live_records`). Callers
    push this also when the player reports no duration (it never does for
    a channel), which :func:`merge_playback` would treat as no progress.
    """
    now_iso = iso8601_utc(now)
    original_state = item.get('state')
    state = dict(original_state) if isinstance(original_state, dict) else _default_state(now_iso)
    state['lastWatched'] = now_iso
    state['timeOffset'] = 0
    state['video_id'] = item.get('_id')
    result = dict(item)
    result['state'] = state
    result['_mtime'] = now_iso
    return result


def rewind_live(item, now=None):
    """Return a NEW LibraryItem dict dismissing a live channel from the
    Recent channels row: stremio-core's `RewindLibraryItem` on a live item
    (src/models/ctx/update_library.rs, commit cfd182c7) sets `timeOffset`
    to 0 AND `lastWatched` to null -- without the latter the channel would
    stay in the row, which is ordered and filtered by `lastWatched`. The
    record itself is kept (it may be in the user's library), and `_mtime`
    advances so the change syncs to the account."""
    original_state = item.get('state')
    state = dict(original_state) if isinstance(original_state, dict) else _default_state(None)
    state['timeOffset'] = 0
    state['lastWatched'] = None
    result = dict(item)
    result['state'] = state
    result['_mtime'] = iso8601_utc(now)
    return result


def rewind_item(item, now=None):
    """Return a NEW LibraryItem dict dismissing a title from Continue
    Watching: stremio-core's `RewindLibraryItem` on a non-live item
    (src/models/ctx/update_library.rs:127-146, 5cddc90a) sets `timeOffset`
    to 0 and nothing else (a live item also loses `lastWatched`, see
    :func:`rewind_live`). `Continue Watching` lists a record only with
    `timeOffset > 0` (`is_in_continue_watching`), so the title leaves the
    row on every client. `_mtime` advances so the change syncs."""
    original_state = item.get('state')
    state = dict(original_state) if isinstance(original_state, dict) else _default_state(None)
    state['timeOffset'] = 0
    result = dict(item)
    result['state'] = state
    result['_mtime'] = iso8601_utc(now)
    return result


def recent_live_records(entries, limit=livetv.RECENT_LIMIT):
    """The live records of `entries` (a ``libraryItem`` datastore read) the
    Recent channels row lists: stremio-core's `LiveTvContinueWatching`
    (src/models/live_tv_continue_watching.rs) -- live (`type` ``tv`` or
    `behaviorHints.isLive`), not removed unless `temp`, with a usable
    `state.lastWatched` -- newest first, capped at `limit`. A record that
    is hostile (not a dict, no string id, an unparseable `lastWatched`) is
    skipped rather than raised on; ties keep the order of `entries`."""
    ranked = []
    for index, item in enumerate(entries or ()):
        if not isinstance(item, dict) or not livetv.is_live(item):
            continue
        if not isinstance(item.get('_id'), str) or not item['_id']:
            continue
        if item.get('removed') and not item.get('temp'):
            continue
        state = item.get('state')
        stamp = _normalize_iso(state.get('lastWatched')) if isinstance(state, dict) else None
        if stamp is None:
            continue
        ranked.append((stamp, index, item))
    # Equal-width UTC strings: string order is time order.
    ranked.sort(key=lambda row: (row[0], -row[1]), reverse=True)
    return [item for _, _, item in ranked[:max(0, limit)]]


def library_add_payload(meta, now=None):
    """Build the LibraryItem an EXPLICIT "Add to Library" action pushes --
    the branch `build_library_item()`'s own docstring named but left
    "outside this module's scope" (library_item.rs:234-256's PhantomData
    constructor only ever produces the IMPLICIT `removed=True`/
    `temp=True` "recently watched, never added" record). Reuses
    `build_library_item()` for every other field (identity/type/name/
    poster/behaviorHints, a brand-new `state`) and flips just those two
    flags to `False` -- the wire signal that this record is a real,
    permanent library entry rather than a transient one.

    Deliberately built fresh from `meta` alone, never from any existing
    server-side record for this id: this addon caches no library items
    (`lib.ui.mystuff._read_library_entries()` re-fetches live every
    time for the same reason), and an explicit "Add" from a title the
    user has never played has no prior `state` to preserve anyway. A
    title that already has a `removed=True` implicit record (e.g. from
    `lib.service_runner`'s playback-progress push) simply gets that
    record's tombstone flag cleared by this same fresh payload landing
    on the SAME `_id` key server-side -- its `state` is not carried
    forward, matching the narrow "meta only" shape this function is
    given.
    """
    item = build_library_item(meta, now)
    item['removed'] = False
    item['temp'] = False
    return item


def library_add_from_existing(meta, existing=None, now=None):
    """The ``datastorePut`` body for an explicit Add to Library.

    ``existing`` is the account row pulled immediately before the put.
    Its ``state`` is kept, so the write does not replace another
    client's playback with a blank record. ``removed`` and ``temp``
    become false. ``_mtime`` is now. ``_ctime`` is now when the row is
    new or was a tombstone, which is the added time Library sorts on.
    An item that is already in the library keeps its original
    ``_ctime``. With no account row this is :func:`library_add_payload`.
    """
    meta = meta or {}
    if not isinstance(existing, dict) or not existing.get('_id'):
        return library_add_payload(meta, now)
    now_iso = iso8601_utc(now)
    result = dict(existing)
    state = result.get('state')
    result['state'] = dict(state) if isinstance(state, dict) else _default_state(now_iso)
    was_removed = bool(result.get('removed'))
    result['removed'] = False
    result['temp'] = False
    result['_mtime'] = now_iso
    if was_removed or not result.get('_ctime'):
        result['_ctime'] = now_iso
    if meta.get('name') and not result.get('name'):
        result['name'] = meta.get('name')
    if meta.get('type') and not result.get('type'):
        result['type'] = meta.get('type')
    if meta.get('poster') and not result.get('poster'):
        result['poster'] = meta.get('poster')
    return result


def library_remove_payload(item, now=None):
    """Return a NEW LibraryItem dict (`item` is never mutated) flagging
    `item` removed -- Stremio's library "delete" is a tombstone
    (`removed=True`), never an actual deletion, precisely so the removal
    itself syncs to every other device on the next `datastoreGet`
    instead of the record just vanishing locally and resurrecting the
    moment another device's own pull re-adds it.

    Every OTHER field of `item` -- including `temp`, `state`, and
    everything else `library_add_payload()`/`merge_playback()` may have
    already set -- is carried through completely unchanged; only
    `removed` and `_mtime` differ in the result, the same "only
    shallow-copy what actually changed" shape `merge_playback()` already
    uses above.
    """
    result = dict(item)
    result['removed'] = True
    result['_mtime'] = iso8601_utc(now)
    return result


def mark_watched_payload(item, watched, now=None, video_ids=None):
    """Return a NEW LibraryItem dict (`item` is never mutated) setting
    `item['state']['flaggedWatched']` to `watched` -- the explicit
    "Mark as watched"/"Mark as unwatched" action, using exactly the
    `flaggedWatched`/`timesWatched` pair `merge_playback()` already
    flips automatically at the 70% threshold (see
    `WATCHED_THRESHOLD_RATIO`); this function just lets the user set the
    same two fields by hand instead of waiting for enough playback.
    Marking watched also zeroes `timeOffset` and sets `lastWatched` to
    now, as upstream's `mark_as_watched(true)` does.

    `timesWatched` increments by exactly one ONLY on the 0->1
    transition (`timesWatched` was 0 and `watched` is True), which is
    what makes this function idempotent: feeding its own output back in
    with the same `watched` value is a no-op past the first call, since
    the second call's `was_watched` reads back the count the first call
    just wrote.

    Marking unwatched resets `timesWatched` to 0, as stremio-core's own
    `LibraryItem::mark_as_watched(false)` does. That counter is not a
    private history here: the official clients decide "watched" from
    `timesWatched > 0` alone (`LibraryItem::watched()`), so an unmark that
    left it standing was undone on every other device (issue #85) and
    Rivulet's own badge (`title_verdicts`) could never clear.

    An `item` with no `state` at all yet (never played, never added)
    gets a fresh default one first, same as `merge_playback()`.

    `video_ids` (a series' video ids in `watchedbitfield.sorted_video_ids`
    order) additionally sets/clears every episode's bit in
    `state.watched`, so official clients show the same per-episode marks.
    If the existing string cannot be trusted the field is left as it was
    -- see the module docstring's CRITICAL note.
    """
    now_iso = iso8601_utc(now)
    original_state = item.get('state')
    state = dict(original_state) if isinstance(original_state, dict) else _default_state(now_iso)

    # `timesWatched`, not `flaggedWatched`: it is what "watched" means
    # upstream, and a record left at flag 1 / times 0 by an official unmark
    # must still count up when marked again.
    was_watched = _whole(state.get('timesWatched')) > 0
    state['flaggedWatched'] = 1 if watched else 0
    if watched:
        # `LibraryItem::mark_as_watched(true)` (library_item.rs:107-118,
        # 5cddc90a): an explicit mark leaves no unfinished playback to
        # continue and counts as a watch just now.
        state['timeOffset'] = 0
        state['lastWatched'] = now_iso
    if watched and not was_watched:
        state['timesWatched'] = _whole(state.get('timesWatched')) + 1
    elif not watched:
        state['timesWatched'] = 0
    if video_ids:
        updated = watchedbitfield.set_all_watched(state.get('watched'), video_ids, watched)
        if updated is not None:
            state['watched'] = updated

    result = dict(item)
    result['state'] = state
    result['_mtime'] = now_iso
    return result


def _normalize_iso(value):
    """`value` -- a Stremio wire timestamp, which chrono emits WITH
    fractional seconds whenever they are non-zero (e.g.
    ``"2026-10-20T21:14:03.512Z"``, unlike the seconds-only form
    :func:`iso8601_utc` writes) -- re-rendered in :func:`iso8601_utc`'s
    exact seconds-precision form, or ``None`` when it is missing or not
    parseable. The local progress cache compares ``updated_at`` values
    as plain strings, which is only sound when every one of them shares
    this single fixed-width format."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    if '.' in text:
        head, _, tail = text.partition('.')
        offset = ''
        for sign in ('+', '-'):
            if sign in tail:
                offset = sign + tail.split(sign, 1)[1]
                break
        text = head + offset
    stamp, offset = text[:19], text[19:]
    if len(offset) == 5 and offset[0] in '+-':
        offset = offset[:3] + ':' + offset[3:]
    if len(stamp) != 19 or stamp[10] != 'T' or len(offset) != 6 or offset[0] not in '+-':
        return None
    try:
        return iso8601_utc(datetime.datetime.fromisoformat(stamp + offset))
    except (ValueError, OverflowError):
        # OverflowError: a year-1 or year-9999 instant whose offset moves
        # the UTC form out of the representable range.
        return None


def progress_from_library_item(item):
    """Project one account `libraryItem` record onto the local progress
    cache's shape -- ``{'type', 'id', 'video_id', 'position_ms',
    'duration_ms', 'updated_at'}`` (the same keys
    ``lib.store.Store.get_progress_entries`` returns) -- or ``None`` when
    the record carries nothing worth resuming or listing as finished.

    The inverse of what :func:`merge_playback` pushes, so a title watched
    in an official Stremio client shows up in Rivulet's Continue
    Watching/Next Up/Recently Watched bands (issue #74):

    * ``video_id`` is the played episode for a series; a movie (or any
      record whose ``state.video_id`` is just its own ``_id``) maps to
      ``None``, the key ``lib.ui.player`` records movie progress under.
    * ``flaggedWatched`` maps to ``position_ms == duration_ms`` -- the
      local cache has no watched flag, it derives "finished" from the
      percentage (``lib.ui.mystuff``), so a finished title must read as
      100%. A flagged record with no known duration uses ``1/1`` for the
      same reason.
    * Skipped: a tombstoned record that is not also ``temp`` (stremio-
      core's own continue-watching filter is ``!removed || temp``), a live
      channel (:func:`lib.livetv.is_live`; never resumable), one
      never played (no ``timeOffset`` and not flagged watched), one with
      no usable ``lastWatched`` (nothing to order it by), and a series
      record without an episode id (nothing to resume into).
    """
    if not isinstance(item, dict):
        return None
    item_id = item.get('_id')
    content_type = item.get('type')
    state = item.get('state')
    # Strings only: the entry is keyed into `progress.json` by joining its
    # id and type, so a numeric/bool/list `_id` or `type` in a hostile
    # record would raise `TypeError` in `Store.merge_remote_progress` and
    # abort the whole pull, not just skip this record.
    if not isinstance(item_id, str) or not isinstance(content_type, str):
        return None
    if not item_id or not content_type or not isinstance(state, dict):
        return None
    if item.get('removed') and not item.get('temp'):
        return None
    if livetv.is_live(item):
        # A channel has nothing to resume or finish (stremio-core's continue
        # watching excludes it); it belongs to the Recent channels row.
        return None
    updated_at = _normalize_iso(state.get('lastWatched'))
    if updated_at is None:
        return None
    try:
        offset = max(0, int(state.get('timeOffset') or 0))
        duration = max(0, int(state.get('duration') or 0))
    except (TypeError, ValueError, OverflowError):
        # OverflowError: Python's `json` accepts the literal `Infinity`, and
        # `int(float('inf'))` raises it -- one hostile record must not abort
        # the whole library pull.
        return None
    if state.get('flaggedWatched'):
        if duration <= 0:
            duration = 1
        offset = duration
    elif offset <= ADVANCED_OFFSET_MS or duration <= 0:
        # `ADVANCED_OFFSET_MS` is `advance_to_video`'s "next episode, not
        # started" marker, not a resume position: the pointer already names
        # the NEXT video, so a 1 ms entry for it would outrank (and, being
        # under `RESUME_MIN_PERCENT`, drop) this device's finished entry
        # for the previous episode, which is what keeps the title in the
        # Next up band. Home's account read lists the record itself.
        return None
    video_id = state.get('video_id')
    if not isinstance(video_id, str) or not video_id or video_id == item_id:
        video_id = None
    if content_type == 'series' and video_id is None:
        return None
    if content_type != 'series':
        video_id = None
    return {
        'type': content_type,
        'id': item_id,
        'video_id': video_id,
        'position_ms': min(offset, duration),
        'duration_ms': duration,
        'updated_at': updated_at,
    }


def item_watched(item):
    """Whether one account `libraryItem` record counts as watched.

    ``state.timesWatched > 0`` is stremio-core's own answer
    (``LibraryItem::watched()``) and the only one used here:
    ``mark_as_watched(false)`` resets just ``timesWatched`` and leaves
    ``flaggedWatched`` as it was, so a record can carry a stale
    ``flaggedWatched = 1`` that every official client already reads as
    unwatched. Every writer that marks a title watched bumps
    ``timesWatched`` (an official mark, a playback past
    :data:`WATCHED_THRESHOLD_RATIO`, and this addon's explicit mark), so
    nothing is lost by ignoring the flag.

    The same rule for every type, deliberately: Stremio draws the check
    on a series poster once ``timesWatched`` is above zero, and for a
    series that counter goes up once per episode played past
    :data:`WATCHED_THRESHOLD_RATIO`, so "one episode seen" is what the
    official apps show and what this reproduces (issue #85). It is not
    "the whole show is finished".
    """
    state = item.get('state') if isinstance(item, dict) else None
    if not isinstance(state, dict):
        return False
    try:
        return int(state.get('timesWatched') or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return False


def title_verdicts(entries):
    """``{title id: (watched, mtime)}`` for every typed record in
    `entries` (a ``libraryItem`` datastore read), movies and series alike.

    ``mtime`` is the record's ``_mtime`` in :func:`iso8601_utc`'s form
    (``''`` when absent/unparseable): it is what lets
    :func:`watched_title_ids` decide whether the account or a local
    playback sample is the more recent word. Tombstoned (``removed``)
    records are kept: removing a title from the library does not unwatch
    it, and a title watched without ever being added is a ``temp``,
    ``removed`` record by construction (:func:`build_library_item`).
    A record with no type is skipped, as everything downstream is keyed by
    a typed card.
    """
    verdicts = {}
    for entry in entries or []:
        if not isinstance(entry, dict) or not entry.get('type'):
            continue
        item_id = entry.get('_id')
        if not isinstance(item_id, str) or not item_id:
            continue
        verdicts[item_id] = (item_watched(entry), _normalize_iso(entry.get('_mtime')) or '')
    return verdicts


def progress_finished(entry):
    """Whether a local progress entry (`Store.get_progress_entries()`
    shape) has played past :data:`WATCHED_THRESHOLD_RATIO` of its
    duration. Strictly past, like :func:`merge_playback`'s own check.

    This reads where playback stopped, while the account flag counts time
    actually watched, so a viewer who skipped ahead can read as finished
    here before the account agrees -- a provisional answer
    :func:`watched_title_ids` hands back to the account the moment the
    account has a newer word.
    """
    try:
        position = int(entry.get('position_ms') or 0)
        duration = int(entry.get('duration_ms') or 0)
        # Inside the `try`: an integer past ~1.8e308 (a JSON number is
        # unbounded) converts fine above but raises OverflowError when the
        # ratio turns it into a float. Such a duration is garbage, and
        # garbage never counts as finished.
        return duration > 0 and position > duration * WATCHED_THRESHOLD_RATIO
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False


def watched_title_ids(verdicts, progress_entries):
    """The frozenset of title ids (movies and series) that should wear the
    watched badge.

    `verdicts` is :func:`title_verdicts` of the account's library (empty
    when signed out or the library has not been read), `progress_entries`
    is `Store.get_progress_entries()`.

    * An account record that says watched wins outright.
    * A title with finished local progress (:func:`progress_finished`) is
      watched: a movie's own entry, or any one episode's entry for a
      series (Stremio's rule is "at least one episode", see
      :func:`item_watched`), even before the playback push has landed on the account,
      which lags by up to ``LIBRARY_PUSH_INTERVAL_SECONDS`` -- UNLESS the
      account has a record at least as new as that local sample. The
      record is then the later word, and for an explicit "Mark as
      unwatched" it is the whole point: the stale 100% sample would
      otherwise keep the badge on for good (local progress has no way to
      say "unwatched").

    Pure and cheap (one pass over each input), so callers compute it once
    per paint and look titles up in the result.
    """
    marks = {item_id for item_id, (watched, _mtime) in verdicts.items() if watched}
    for entry in progress_entries or []:
        if not isinstance(entry, dict) or not entry.get('type'):
            continue
        item_id = entry.get('id')
        if not isinstance(item_id, str) or item_id in marks or not progress_finished(entry):
            continue
        account = verdicts.get(item_id)
        if account is not None and account[1] >= str(entry.get('updated_at') or ''):
            continue
        marks.add(item_id)
    return frozenset(marks)


def newer_verdicts(older, newer):
    """Two :func:`title_verdicts` maps folded into one, keeping per title
    the verdict with the later ``mtime`` (``newer`` on a tie).

    Two reads of the same account can disagree only by age: the cached
    copy the background pull wrote (``Store.get_library_cache``) and a
    live read this process made since (Home's Continue/Library rows).
    Neither is newer as a whole -- the pull may have run after the live
    read, or a title may have changed on another device in between -- so
    the comparison is per record, on the record's own ``_mtime``.
    """
    merged = dict(older)
    for item_id, verdict in newer.items():
        current = merged.get(item_id)
        if current is None or verdict[1] >= current[1]:
            merged[item_id] = verdict
    return merged


def episode_ticked(percent):
    """Whether an episode row that displays `percent` (the rounded 0-100
    "N% WATCHED" figure the series page prints from local progress, or
    ``None`` when it prints nothing) wears the watched tick.

    The tick sits next to that printed figure, so it is decided on the
    same rounded number, at :data:`WATCHED_THRESHOLD_RATIO` -- the point
    the account counts the episode as watched -- rather than on
    :func:`progress_finished`'s strict ``>`` over raw milliseconds: a row
    reading "70% WATCHED" with no tick beside it would look like a bug.
    """
    return percent is not None and percent >= round(WATCHED_THRESHOLD_RATIO * 100)


#: The ``libraryItem`` fields ``Store.get_library_cache`` keeps per record:
#: exactly what :func:`title_verdicts` and the pending-write overlay
#: (``lib.ui.libraryaction.apply_library_writes``) read. A full record runs
#: to a kilobyte (name, poster, behaviour hints, the episode bitfield); a
#: slim one is under a hundred bytes, which is what lets the service
#: rewrite the file on every pull. A new reader of the cache that needs
#: another field adds it here.
#: `temp`, `behaviorHints` and `state.noNotif`/`lastWatched` are what
#: `lib.stremio.lastvideos.should_pull`/`new_videos` read.
_SLIM_ITEM_KEYS = ('_id', 'type', 'removed', 'temp', 'behaviorHints', '_mtime')
_SLIM_STATE_KEYS = ('timesWatched', 'noNotif', 'lastWatched')


def slim_library_item(item):
    """`item` (one account ``libraryItem`` record) cut down to the fields
    the watched verdict reads, still in wire shape (``state`` nested) so
    :func:`title_verdicts` accepts it unchanged; or ``None`` for a record
    with no string ``_id`` to key it by."""
    if not isinstance(item, dict):
        return None
    item_id = item.get('_id')
    if not isinstance(item_id, str) or not item_id:
        return None
    slim = {key: item.get(key) for key in _SLIM_ITEM_KEYS}
    state = item.get('state')
    if isinstance(state, dict):
        slim['state'] = {key: state.get(key) for key in _SLIM_STATE_KEYS}
    return slim
