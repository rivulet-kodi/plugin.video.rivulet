# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Binge-watching: "what plays next" - pure logic, no Kodi imports, so
every branch here is exercised directly by tests/test_binge.py with
plain dicts (no tests/kodistubs fakes needed).

Upstream (`stremio-core`) treats "which video comes after this one" and
"which of its streams to auto-play" as two separate, always-computed
questions - `next_video_update()`/`next_streams_update()`/
`next_stream_update()` in `src/models/player.rs` populate `Player.next_video`/
`.next_streams`/`.next_stream` unconditionally; commit 632ef1503e
("fix(Player): next_video streams population", 2025-11-27) even strips
the last `ProfileSettings.binge_watching` check out of
`next_stream_update()` entirely, and commit dad7d619d5 ("fix: player -
populate next_video regardless of User's binge_watching setting",
2025-10-23) does the same one layer up - the user's binge-watching
setting only ever gates whether the picked stream gets AUTO-PLAYED, not
whether it gets computed. `lib.ui.streamswindow` mirrors that split:
this module always answers "what's next" and "which stream matches",
and `streamswindow._try_binge_watch()` is the one place that reads the
Kodi-side 'binge_enable' setting before ever calling in here.

`next_video()` mirrors `types::resource::meta_item::MetaItem::next_video()`
(walks the SAME season/episode-then-release-date ordering
`types::library::library_item::LibraryItemState::watched_bitfield()` sorts
by, lines 264-305) plus its "never cross from a real episode into season 0
Specials" guard (meta_item.rs lines 271-291: the filter rejects a next
candidate whose season is 0 unless the CURRENT video is already in season
0 too). Rivulet additionally treats a video with no season/episode at all
(a malformed/partial addon response) the same as a Special - missing
series_info, deliberately, is exactly as unfit to silently "continue" from
as season 0 is.

`next_video()` also follows upstream's other two guards (meta_item.rs
:303-332, 5cddc90a): a live item has no next video, and a next video
whose `released` date is still in the future is not offered (an episode
announced but not yet aired has no streams to play).

`pick_binge_stream()` mirrors `types::resource::stream::Stream::is_binge_match()`
(stream.rs lines 140-149: two streams "binge-match" only when both carry a
`behaviorHints.bingeGroup` and it's equal) plus the Kodi-side fallback the
Rust model leaves to its caller: `sort_streams()` has already ranked the
next episode's own pairs by quality, so "no match" falls back to the best
of THOSE rather than nothing at all. That fallback is a deliberate Kodi
choice, not a parity gap: upstream's `next_stream_update()` auto-plays
only a binge-group match and otherwise leaves the choice to the user,
while a Kodi viewer who enabled binge-watching and is shown a countdown
expects the next episode to start, so the best-ranked stream plays.
"""

import datetime
import re

from lib import livetv
from lib.ui.playbackmeta import coerce_int


def next_video(meta, current_video_id, now=None):
    """Return the `meta['videos']` entry that follows `current_video_id`
    in season/episode/release-date order, or `None` when there is none -
    including when `current_video_id` isn't found at all, or the next
    entry in order would cross from a real episode into season-0
    Specials (or a video with no season/episode info at all - see the
    module docstring). `None` for a live item, and for a next entry whose
    `released` is after `now` (default: the current time).
    """
    if livetv.is_live(meta):
        return None
    videos = (meta or {}).get('videos') or []
    ordered = sorted(videos, key=_sort_key)

    position = None
    for index, video in enumerate(ordered):
        if video.get('id') == current_video_id:
            position = index
            break
    if position is None or position + 1 >= len(ordered):
        return None

    current, candidate = ordered[position], ordered[position + 1]
    current_season = coerce_int(current.get('season'))
    candidate_season = coerce_int(candidate.get('season'))
    if candidate_season == 0 and current_season != 0:
        return None
    if not _released(candidate, now):
        return None
    return candidate


#: ``YYYY-MM-DD`` alone, or ``YYYY-MM-DDTHH:MM:SS``, optional fraction, optional ``Z`` or ``+HH:MM``
#: / ``-HHMM`` offset. Hand-parsed because the 3.8 floor's `fromisoformat`
#: takes neither ``Z`` nor a three-digit fraction with an offset, and
#: `strptime` is avoided (see `lib.library`, "Parse dates without strptime").
_RELEASED_RE = re.compile(
    r'(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:(Z)|([+-])(\d{2}):?(\d{2}))?|$)',
)


def _released_at(released):
    """`released` as an aware UTC datetime, or None when it is not a
    timestamp. A value without an offset is read as UTC, as it always was;
    one with an offset is converted, so ``01:00+02:00`` is 23:00 UTC the day
    before, not 01:00 UTC."""
    if not isinstance(released, str):
        return None
    match = _RELEASED_RE.match(released.strip())
    if match is None:
        return None
    # A date alone (no time part) is midnight UTC: the episode is unaired
    # until that day starts, not already out.
    year, month, day, hour, minute, second = (int(match.group(index) or 0) for index in range(1, 7))
    try:
        moment = datetime.datetime(year, month, day, hour, minute, second, tzinfo=datetime.timezone.utc)
        if match.group(8):
            offset = datetime.timedelta(hours=int(match.group(9)), minutes=int(match.group(10)))
            moment -= offset if match.group(8) == '+' else -offset
    except (ValueError, OverflowError):
        return None
    return moment


def _released(video, now=None):
    """Whether `video` has aired by `now` (upstream: no date, or a date not
    after now). Both sides are compared as UTC instants, the date's own
    offset honoured (`AddonClient.meta` passes `released` through as the
    addon wrote it); a value that is not a timestamp counts as released
    rather than hiding the episode."""
    moment = _released_at(video.get('released'))
    if moment is None:
        return True
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    return moment <= now


def _sort_key(video):
    """(season==0-or-missing, season, episode, released) ascending -
    Specials/missing-series-info sort after every real season (matching
    `lib.ui.detailwindow._ordered_videos()`'s existing "Specials last"
    convention, which is also exactly what makes `next_video()`'s season-0
    guard above reachable: without it, a regular season finale's "next"
    slot in this ordering IS the first Special/malformed entry), with
    release date (ISO 8601 strings sort correctly as plain text; coerced to
    text because the value is addon-controlled and a number next to a
    string raises in `sorted()`) as the
    final tiebreaker for entries that tie on season/episode - mirroring
    `LibraryItemState::watched_bitfield()`'s three-key sort shape."""
    # Coerced: an addon sending "10" and "2" as strings would otherwise
    # sort lexicographically, and a mix of int and str raises in sorted().
    season = coerce_int(video.get('season'))
    episode = coerce_int(video.get('episode'))
    return (season == 0, season, episode, str(video.get('released') or ''))


def pick_binge_stream(pairs, binge_group):
    """From `pairs` (the next episode's own already-fetched, already
    sorted `(info, stream)` list - whatever order `sort_streams()` left
    it in, which for the `none` key is the addons' own), return
    the first pair whose `info['binge_group']` equals `binge_group` (the
    just-played stream's own binge group - same release group/quality,
    which is precisely what `behaviorHints.bingeGroup` is for), or the
    first pair otherwise. `None` only when `pairs` itself is empty.
    """
    if binge_group:
        for pair in pairs:
            info, _stream = pair
            if info.get('binge_group') == binge_group:
                return pair
    return pairs[0] if pairs else None
