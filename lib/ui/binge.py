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

from lib import livetv
from lib.library import iso8601_utc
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
    if not _released(candidate, iso8601_utc(now)):
        return None
    return candidate


def _released(video, now_iso):
    """Whether `video` has aired by `now_iso` (upstream: no date, or a date
    not after now). Compared as the fixed-width ``YYYY-MM-DDTHH:MM:SS`` text
    `lib.stremio.lastvideos` also reads; a value that is not a timestamp
    counts as released rather than hiding the episode."""
    released = video.get('released')
    if not isinstance(released, str) or len(released) < 19:
        return True
    return released[:19] + 'Z' <= now_iso


def _sort_key(video):
    """(season==0-or-missing, season, episode, released) ascending -
    Specials/missing-series-info sort after every real season (matching
    `lib.ui.detailwindow._ordered_videos()`'s existing "Specials last"
    convention, which is also exactly what makes `next_video()`'s season-0
    guard above reachable: without it, a regular season finale's "next"
    slot in this ordering IS the first Special/malformed entry), with
    release date (ISO 8601 strings sort correctly as plain text) as the
    final tiebreaker for entries that tie on season/episode - mirroring
    `LibraryItemState::watched_bitfield()`'s three-key sort shape."""
    # Coerced: an addon sending "10" and "2" as strings would otherwise
    # sort lexicographically, and a mix of int and str raises in sorted().
    season = coerce_int(video.get('season'))
    episode = coerce_int(video.get('episode'))
    return (season == 0, season, episode, video.get('released') or '')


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
