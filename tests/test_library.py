# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Tests for lib.library: pure-Python LibraryItem construction and
playback-progress merging (no `xbmc*` imports, no network).

Reference: stremio-core 0.71.2 (5cddc90a) --
src/types/library/library_item.rs (LibraryItem/LibraryItemState field
shapes and the PhantomData meta-preview constructor), src/models/player.rs
(ActionPlayer::TimeChanged's merge semantics :func:`lib.library.
merge_playback` mirrors), src/unit_tests/ctx/add_to_library.rs (the
pinned datastorePut wire fixture).
"""
import datetime

import pytest

import lib.library as library
from lib.stremio import watchedbitfield

NOW = datetime.datetime(2020, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
LATER = datetime.datetime(2020, 1, 1, 0, 5, 0, tzinfo=datetime.timezone.utc)
NOW_ISO = "2020-01-01T00:00:00Z"
LATER_ISO = "2020-01-01T00:05:00Z"


def _play(item, position, duration, **kwargs):
    """`merge_playback` with an hour of wall clock since the previous
    sample, for the tests that model continuous playback on one frozen
    `now`; the wall-clock cap has its own tests below."""
    kwargs.setdefault('elapsed_ms', 3_600_000)
    return library.merge_playback(item, position, duration, **kwargs)


def _meta(**overrides):
    meta = {"id": "tt1", "name": "A Movie", "type": "movie"}
    meta.update(overrides)
    return meta


# --- iso8601_utc -------------------------------------------------------


def test_iso8601_utc_formats_seconds_precision_with_z_suffix():
    assert library.iso8601_utc(NOW) == NOW_ISO


def test_iso8601_utc_converts_non_utc_timezone():
    tz = datetime.timezone(datetime.timedelta(hours=2))
    dt = datetime.datetime(2020, 1, 1, 2, 0, 0, tzinfo=tz)
    assert library.iso8601_utc(dt) == NOW_ISO


def test_iso8601_utc_treats_naive_datetime_as_utc():
    dt = datetime.datetime(2020, 1, 1, 0, 0, 0)
    assert library.iso8601_utc(dt) == NOW_ISO


def test_iso8601_utc_defaults_to_now_when_omitted():
    result = library.iso8601_utc()
    assert result.endswith("Z")
    assert len(result) == len(NOW_ISO)


# --- build_library_item -------------------------------------------------


def test_build_library_item_matches_pinned_upstream_shape():
    """Mirrors library_item.rs:176-195's PhantomData constructor: a
    brand-new item starts removed=True, temp=True (see the module
    docstring for why -- this is the "recently watched, not explicitly
    added to library" record, not a permanent library entry)."""
    item = library.build_library_item(_meta(), now=NOW)

    assert item == {
        "_id": "tt1",
        "name": "A Movie",
        "type": "movie",
        "poster": None,
        "posterShape": "poster",
        "removed": True,
        "temp": True,
        "_ctime": NOW_ISO,
        "_mtime": NOW_ISO,
        "state": {
            "lastWatched": NOW_ISO,
            "timeWatched": 0,
            "timeOffset": 0,
            "overallTimeWatched": 0,
            "timesWatched": 0,
            "flaggedWatched": 0,
            "duration": 0,
            "video_id": None,
            "watched": None,
            "noNotif": False,
        },
        "behaviorHints": {
            "defaultVideoId": None,
            "featuredVideoId": None,
            "hasScheduledVideos": False,
        },
    }


def test_build_library_item_carries_poster_and_poster_shape():
    item = library.build_library_item(
        _meta(poster="https://example.com/p.jpg", posterShape="landscape")
    )
    assert item["poster"] == "https://example.com/p.jpg"
    assert item["posterShape"] == "landscape"


def test_build_library_item_carries_behavior_hints():
    item = library.build_library_item(_meta(behaviorHints={
        "defaultVideoId": "tt1:1:1", "featuredVideoId": "tt1:1:2", "hasScheduledVideos": True,
    }))
    assert item["behaviorHints"] == {
        "defaultVideoId": "tt1:1:1", "featuredVideoId": "tt1:1:2", "hasScheduledVideos": True,
    }


def test_build_library_item_defaults_name_and_type_when_absent():
    item = library.build_library_item({"id": "tt1"})
    assert item["name"] == ""
    assert item["type"] == ""


# --- merge_playback: ms passthrough / basic accumulation ------------------


def test_merge_playback_sets_time_offset_and_duration_from_first_sample():
    item = library.build_library_item(_meta(), now=NOW)
    merged = _play(item, 5000, 90000, video_id="tt1", now=LATER)
    assert merged["state"]["timeOffset"] == 5000
    assert merged["state"]["duration"] == 90000


def test_merge_playback_never_mutates_the_input_item():
    item = library.build_library_item(_meta(), now=NOW)
    snapshot = dict(item)
    _play(item, 5000, 90000, video_id="tt1", now=LATER)
    assert item == snapshot


def test_merge_playback_updates_mtime_and_last_watched():
    item = library.build_library_item(_meta(), now=NOW)
    merged = _play(item, 1000, 90000, video_id="tt1", now=LATER)
    assert merged["_mtime"] == LATER_ISO
    assert merged["state"]["lastWatched"] == LATER_ISO


def test_merge_playback_accumulates_time_watched_across_calls_for_the_same_video():
    """A fresh item's `state.video_id` starts `None`, so its VERY FIRST
    merge always takes the "video changed" branch (matching upstream:
    selecting ANY video, even for the first time, resets `timeWatched`
    to 0) -- real accumulation only shows up from the SECOND sample of
    the same video onward."""
    item = library.build_library_item(_meta(), now=NOW)
    c1 = _play(item, 1000, 90000, video_id="tt1", now=NOW)
    assert c1["state"]["timeWatched"] == 0
    assert c1["state"]["timeOffset"] == 1000

    c2 = _play(c1, 4000, 90000, video_id="tt1", now=LATER)
    assert c2["state"]["timeWatched"] == 3000  # delta since c1's timeOffset (1000)
    assert c2["state"]["overallTimeWatched"] == 3000
    assert c2["state"]["timeOffset"] == 4000


def test_merge_playback_backward_seek_does_not_advance_time_offset_or_duration():
    item = library.build_library_item(_meta(), now=NOW)
    item["state"]["video_id"] = "tt1"  # already-known video: no first-call reset noise
    forward = _play(item, 50000, 90000, video_id="tt1", now=NOW)
    assert forward["state"]["timeOffset"] == 50000

    backward = _play(forward, 10000, 90000, video_id="tt1", now=LATER)
    assert backward["state"]["timeOffset"] == 50000  # unchanged, not moved back to 10000
    assert backward["state"]["duration"] == 90000


def test_merge_playback_backward_seek_does_not_subtract_watched_time():
    item = library.build_library_item(_meta(), now=NOW)
    item["state"]["video_id"] = "tt1"
    forward = _play(item, 50000, 90000, video_id="tt1", now=NOW)
    time_watched_after_forward = forward["state"]["timeWatched"]
    assert time_watched_after_forward == 50000

    backward = _play(forward, 10000, 90000, video_id="tt1", now=LATER)
    assert backward["state"]["timeWatched"] == time_watched_after_forward  # delta clamped to 0


def test_merge_playback_clamps_negative_position_and_duration_to_zero():
    item = library.build_library_item(_meta(), now=NOW)
    merged = _play(item, -500, -10, video_id="tt1", now=NOW)
    assert merged["state"]["timeOffset"] == 0
    assert merged["state"]["duration"] == 0


# --- merge_playback: video_id resolution/fallback chain ------------------


def test_merge_playback_uses_explicit_video_id_when_given():
    item = library.build_library_item(_meta(type="series"), now=NOW)
    merged = _play(item, 1000, 90000, video_id="tt1:1:2", now=NOW)
    assert merged["state"]["video_id"] == "tt1:1:2"


def test_merge_playback_falls_back_to_default_video_id_when_none_given():
    item = library.build_library_item(
        _meta(behaviorHints={"defaultVideoId": "tt1:default"}), now=NOW
    )
    merged = _play(item, 1000, 90000, video_id=None, now=NOW)
    assert merged["state"]["video_id"] == "tt1:default"


def test_merge_playback_falls_back_to_meta_id_when_no_video_id_or_default():
    item = library.build_library_item(_meta(), now=NOW)  # no behaviorHints.defaultVideoId
    merged = _play(item, 1000, 90000, video_id=None, now=NOW)
    assert merged["state"]["video_id"] == "tt1"  # the item's own _id


def test_merge_playback_video_id_change_resets_time_watched_and_folds_into_overall():
    item = library.build_library_item(_meta(type="series"), now=NOW)
    item["state"]["video_id"] = "tt1:1:1"  # already watching this episode
    watched_ep1 = _play(item, 60000, 90000, video_id="tt1:1:1", now=NOW)
    assert watched_ep1["state"]["timeWatched"] == 60000

    switched = _play(watched_ep1, 5000, 100000, video_id="tt1:1:2", now=LATER)
    assert switched["state"]["video_id"] == "tt1:1:2"
    assert switched["state"]["timeWatched"] == 0
    assert switched["state"]["flaggedWatched"] == 0
    # overallTimeWatched had already accumulated 60000 while ep1 played (the
    # "same video" branch adds to it too, matching player.rs:550-556), then
    # gains ep1's final timeWatched (60000) again on the switch itself
    # (player.rs:541-546) -- ported byte-for-byte from upstream.
    assert switched["state"]["overallTimeWatched"] == 120000


def test_merge_playback_video_id_change_resets_stale_time_offset_even_at_position_zero():
    """Without an explicit reset, a call landing at EXACTLY position=0
    right when the video switches would otherwise leave the OLD video's
    timeOffset in place (the forward-only `position_ms > previous_offset`
    guard is a strict `>`), silently discarding the new video's early
    watched time on every subsequent sample. Regression coverage for
    that."""
    item = library.build_library_item(_meta(type="series"), now=NOW)
    item["state"]["video_id"] = "tt1:1:1"
    watched_ep1 = _play(item, 91000, 100000, video_id="tt1:1:1", now=NOW)
    assert watched_ep1["state"]["flaggedWatched"] == 1

    switched = _play(watched_ep1, 0, 100000, video_id="tt1:1:2", now=LATER)
    assert switched["state"]["timeOffset"] == 0  # not left at ep1's stale 91000

    resumed = _play(switched, 91000, 100000, video_id="tt1:1:2", now=LATER)
    assert resumed["state"]["timeWatched"] == 91000  # accumulated from the reset baseline


# --- merge_playback: watched threshold (70%, stremio-core's own) ------------------------------


def test_merge_playback_below_threshold_does_not_flag_watched():
    item = library.build_library_item(_meta(), now=NOW)
    item["state"]["video_id"] = "tt1"
    merged = _play(item, 69000, 100000, video_id="tt1", now=NOW)
    assert merged["state"]["flaggedWatched"] == 0
    assert merged["state"]["timesWatched"] == 0


def test_merge_playback_crossing_threshold_flags_watched_and_increments_times_watched():
    item = library.build_library_item(_meta(), now=NOW)
    item["state"]["video_id"] = "tt1"
    merged = _play(item, 71000, 100000, video_id="tt1", now=NOW)
    assert merged["state"]["flaggedWatched"] == 1
    assert merged["state"]["timesWatched"] == 1


def test_merge_playback_exactly_at_threshold_boundary_not_yet_flagged():
    """`WATCHED_THRESHOLD_RATIO` is a strict `>`, not `>=` -- exactly 70%
    watched time has not yet crossed it."""
    item = library.build_library_item(_meta(), now=NOW)
    item["state"]["video_id"] = "tt1"
    duration_ms = 100000
    exact_threshold = int(duration_ms * library.WATCHED_THRESHOLD_RATIO)
    merged = _play(item, exact_threshold, duration_ms, video_id="tt1", now=NOW)
    assert merged["state"]["flaggedWatched"] == 0
    assert merged["state"]["timesWatched"] == 0


def test_merge_playback_threshold_flips_exactly_once_across_repeated_calls():
    """Repeated samples past the threshold for the SAME video must not
    keep incrementing timesWatched."""
    item = library.build_library_item(_meta(), now=NOW)
    item["state"]["video_id"] = "tt1"
    merged = _play(item, 91000, 100000, video_id="tt1", now=NOW)
    assert merged["state"]["timesWatched"] == 1

    merged = _play(merged, 95000, 100000, video_id="tt1", now=LATER)
    assert merged["state"]["timesWatched"] == 1
    assert merged["state"]["flaggedWatched"] == 1


def test_merge_playback_next_episode_can_flag_watched_again():
    """flaggedWatched resets to 0 on a video_id change, so a series item
    can flag "watched" once PER EPISODE -- not just once ever."""
    item = library.build_library_item(_meta(type="series"), now=NOW)
    item["state"]["video_id"] = "tt1:1:1"
    ep1 = _play(item, 91000, 100000, video_id="tt1:1:1", now=NOW)
    assert ep1["state"]["timesWatched"] == 1

    ep2_start = _play(ep1, 0, 100000, video_id="tt1:1:2", now=LATER)
    assert ep2_start["state"]["flaggedWatched"] == 0

    ep2_watched = _play(ep2_start, 91000, 100000, video_id="tt1:1:2", now=LATER)
    assert ep2_watched["state"]["flaggedWatched"] == 1
    assert ep2_watched["state"]["timesWatched"] == 2


# --- merge_playback: state.watched bitfield NEVER synthesised -------------


def test_merge_playback_carries_over_watched_bitfield_untouched():
    """CRITICAL invariant: this addon does not implement the
    stremio-watched-bitfield encoding, so an existing item's real
    `state.watched` value must survive a merge byte-for-byte."""
    item = library.build_library_item(_meta(type="series"), now=NOW)
    item["state"]["watched"] = "eJwDAAAAAAE="  # opaque real bitfield, must never be touched
    item["state"]["video_id"] = "tt1:1:1"
    merged = _play(item, 91000, 100000, video_id="tt1:1:1", now=LATER)
    assert merged["state"]["watched"] == "eJwDAAAAAAE="


def test_merge_playback_leaves_watched_as_none_for_a_fresh_item():
    item = library.build_library_item(_meta(), now=NOW)
    assert item["state"]["watched"] is None
    merged = _play(item, 1000, 90000, video_id="tt1", now=NOW)
    assert merged["state"]["watched"] is None


def test_merge_playback_preserves_other_top_level_fields_unchanged():
    item = library.build_library_item(_meta(poster="https://example.com/p.jpg"), now=NOW)
    merged = _play(item, 1000, 90000, video_id="tt1", now=LATER)
    assert merged["_id"] == item["_id"]
    assert merged["name"] == item["name"]
    assert merged["type"] == item["type"]
    assert merged["poster"] == item["poster"]
    assert merged["removed"] == item["removed"]
    assert merged["temp"] == item["temp"]
    assert merged["_ctime"] == item["_ctime"]
    assert merged["behaviorHints"] == item["behaviorHints"]


def test_merge_playback_tolerates_item_with_no_state_key_at_all():
    """A caller-supplied dict missing `state` entirely (e.g. a
    hand-built minimal fixture) must still merge cleanly, not raise."""
    item = {"_id": "tt1", "name": "n", "type": "movie", "behaviorHints": {}}
    merged = _play(item, 1000, 90000, video_id="tt1", now=NOW)
    assert merged["state"]["timeOffset"] == 1000
    assert merged["state"]["duration"] == 90000


# --- library_add_payload --------------------------------------------------


def test_library_add_payload_matches_build_library_item_with_removed_and_temp_false():
    """The ONLY difference from `build_library_item()` is the two flags
    that flip a transient "recently watched" record into a real,
    permanent library entry."""
    built = library.build_library_item(_meta(), now=NOW)
    added = library.library_add_payload(_meta(), now=NOW)
    assert added == dict(built, removed=False, temp=False)


def test_library_add_payload_carries_poster_and_behavior_hints():
    added = library.library_add_payload(
        _meta(poster="https://example.com/p.jpg", behaviorHints={"defaultVideoId": "tt1:1:1"}),
        now=NOW,
    )
    assert added["poster"] == "https://example.com/p.jpg"
    assert added["behaviorHints"]["defaultVideoId"] == "tt1:1:1"


def test_library_add_payload_does_not_mutate_meta():
    meta = _meta()
    snapshot = dict(meta)
    library.library_add_payload(meta, now=NOW)
    assert meta == snapshot


# --- library_remove_payload -------------------------------------------------


def test_library_remove_payload_flags_removed_and_bumps_mtime():
    item = library.build_library_item(_meta(), now=NOW)
    removed = library.library_remove_payload(item, now=LATER)
    assert removed["removed"] is True
    assert removed["_mtime"] == LATER_ISO


def test_library_remove_payload_preserves_every_unrelated_field():
    """A tombstone MUST NOT disturb `temp`, `state`, name/poster/etc -
    only `removed`/`_mtime` may differ, so an already-explicit library
    entry (temp=False) stays temp=False after removal rather than
    looking like it was never really added."""
    item = library.library_add_payload(_meta(poster="https://example.com/p.jpg"), now=NOW)
    item = library.merge_playback(item, 5000, 90000, video_id="tt1", now=NOW)
    removed = library.library_remove_payload(item, now=LATER)
    for key, value in item.items():
        if key in ("removed", "_mtime"):
            continue
        assert removed[key] == value
    assert removed["temp"] is False
    assert removed["state"] == item["state"]


def test_library_remove_payload_does_not_mutate_input_item():
    item = library.build_library_item(_meta(), now=NOW)
    snapshot = dict(item)
    library.library_remove_payload(item, now=LATER)
    assert item == snapshot


# --- mark_watched_payload ----------------------------------------------------


def test_mark_watched_payload_sets_flagged_watched_and_increments_counter():
    item = library.build_library_item(_meta(), now=NOW)
    watched = library.mark_watched_payload(item, True, now=LATER)
    assert watched["state"]["flaggedWatched"] == 1
    assert watched["state"]["timesWatched"] == 1
    assert watched["_mtime"] == LATER_ISO


def test_mark_watched_payload_unwatched_clears_flag_and_counter():
    """stremio-core's `mark_as_watched(false)` zeroes `timesWatched`, and
    `LibraryItem::watched()` is `timesWatched > 0`: leaving the counter up
    kept the title watched on every official client (issue #85)."""
    item = library.build_library_item(_meta(), now=NOW)
    watched = library.mark_watched_payload(item, True, now=NOW)
    unwatched = library.mark_watched_payload(watched, False, now=LATER)
    assert unwatched["state"]["flaggedWatched"] == 0
    assert unwatched["state"]["timesWatched"] == 0
    assert not library.item_watched(unwatched)


def test_watched_threshold_matches_stremio_core():
    """`WATCHED_THRESHOLD_COEF` in stremio-core's src/constants.rs."""
    assert library.WATCHED_THRESHOLD_RATIO == 0.7


def test_mark_watched_payload_idempotent_across_repeated_calls():
    """Feeding the previous call's own output back in with the same
    `watched` value must not double-count `timesWatched`."""
    item = library.build_library_item(_meta(), now=NOW)
    once = library.mark_watched_payload(item, True, now=NOW)
    twice = library.mark_watched_payload(once, True, now=LATER)
    thrice = library.mark_watched_payload(twice, True, now=LATER)
    assert once["state"]["timesWatched"] == 1
    assert twice["state"]["timesWatched"] == 1
    assert thrice["state"]["timesWatched"] == 1


def test_mark_watched_payload_never_touches_watched_bitfield():
    """CRITICAL invariant shared with `merge_playback()`: the per-episode
    stremio-watched-bitfield is carried over byte-for-byte, never
    synthesised."""
    item = library.build_library_item(_meta(), now=NOW)
    item["state"]["watched"] = "eJwDAAAAAAE="
    watched = library.mark_watched_payload(item, True, now=NOW)
    assert watched["state"]["watched"] == "eJwDAAAAAAE="


def test_mark_watched_payload_tolerates_item_with_no_state_key_at_all():
    item = {"_id": "tt1", "name": "n", "type": "movie", "behaviorHints": {}}
    watched = library.mark_watched_payload(item, True, now=NOW)
    assert watched["state"]["flaggedWatched"] == 1
    assert watched["state"]["timesWatched"] == 1


def test_mark_watched_payload_does_not_mutate_input_item():
    item = library.build_library_item(_meta(), now=NOW)
    snapshot = dict(item)
    state_snapshot = dict(item["state"])
    library.mark_watched_payload(item, True, now=LATER)
    assert item == snapshot
    assert item["state"] == state_snapshot


# --- progress_from_library_item (issue #74 pull) -----------------------


def _remote(**overrides):
    state = {
        "lastWatched": "2026-10-20T21:14:03.512Z",
        "timeOffset": 600000,
        "duration": 3000000,
        "flaggedWatched": 0,
        "video_id": "tt9:1:2",
    }
    state.update(overrides.pop("state", {}))
    item = {"_id": "tt9", "type": "series", "removed": False, "temp": True, "state": state}
    item.update(overrides)
    return item


def test_progress_from_series_record_keys_episode_and_normalizes_time():
    assert library.progress_from_library_item(_remote()) == {
        "type": "series", "id": "tt9", "video_id": "tt9:1:2",
        "position_ms": 600000, "duration_ms": 3000000,
        "updated_at": "2026-10-20T21:14:03Z",
    }


def test_progress_from_movie_record_uses_none_video_id():
    entry = library.progress_from_library_item(
        _remote(_id="tt1", type="movie", state={"video_id": "tt1", "lastWatched": "2026-10-20T21:14:03Z"}),
    )
    assert entry["video_id"] is None
    assert entry["updated_at"] == "2026-10-20T21:14:03Z"


def test_progress_flagged_watched_reads_as_finished():
    entry = library.progress_from_library_item(_remote(state={"flaggedWatched": 1, "timeOffset": 0}))
    assert entry["position_ms"] == entry["duration_ms"] == 3000000


def test_progress_flagged_watched_without_duration_is_still_finished():
    entry = library.progress_from_library_item(
        _remote(state={"flaggedWatched": 1, "timeOffset": 0, "duration": 0}),
    )
    assert entry["position_ms"] == entry["duration_ms"] == 1


def test_progress_skips_unplayed_tombstoned_and_undatable_records():
    assert library.progress_from_library_item(_remote(state={"timeOffset": 0})) is None
    assert library.progress_from_library_item(_remote(removed=True, temp=False)) is None
    assert library.progress_from_library_item(_remote(state={"lastWatched": None})) is None
    assert library.progress_from_library_item(_remote(state={"lastWatched": "garbage"})) is None
    assert library.progress_from_library_item(_remote(state={"video_id": "tt9"})) is None
    assert library.progress_from_library_item({"_id": "tt9"}) is None


def test_progress_from_library_item_ignores_infinite_numbers():
    """`json` parses the literal `Infinity`; `int(float('inf'))` raises
    OverflowError, which must drop that record rather than abort the pull."""
    assert library.progress_from_library_item(
        _remote(state={"lastWatched": "2026-01-02T03:04:05Z", "timeOffset": float("inf"), "duration": 1000})
    ) is None


def test_mark_watched_payload_updates_watched_bitfield_for_all_videos():
    from lib.stremio import watchedbitfield as wb
    ids = ['tt1:1:1', 'tt1:1:2', 'tt1:1:3']
    item = {'_id': 'tt1', 'state': {'flaggedWatched': 0, 'timesWatched': 0, 'watched': None}}
    done = library.mark_watched_payload(item, True, video_ids=ids)
    assert wb.watched_video_ids(done['state']['watched'], ids) == set(ids)
    undone = library.mark_watched_payload(done, False, video_ids=ids)
    assert wb.watched_video_ids(undone['state']['watched'], ids) == set()


def test_mark_watched_payload_keeps_untrusted_bitfield():
    item = {'_id': 'tt1', 'state': {'watched': 'garbage'}}
    done = library.mark_watched_payload(item, True, video_ids=['a', 'b'])
    assert done['state']['watched'] == 'garbage'


# --- watched derivation (issue #85) ------------------------------------------


def _record(item_id="tt1", kind="movie", mtime=NOW_ISO, **state):
    return {"_id": item_id, "type": kind, "_mtime": mtime, "removed": False, "state": state}


def _progress(item_id="tt1", position=80000, duration=100000, updated_at=LATER_ISO, video_id=None, kind="movie"):
    return {"id": item_id, "type": kind, "video_id": video_id, "position_ms": position,
            "duration_ms": duration, "updated_at": updated_at}


@pytest.mark.parametrize("state, expected", [
    # What an official client's "Mark as watched" writes: the counter alone.
    ({"timesWatched": 1}, True),
    # An official unmark resets the counter and leaves the flag standing.
    ({"flaggedWatched": 1, "timesWatched": 0}, False),
    ({"flaggedWatched": 1}, False),
    ({"flaggedWatched": 1, "timesWatched": 2}, True),
    ({"flaggedWatched": 0, "timesWatched": 0}, False),
    ({}, False),
    ({"timesWatched": "x"}, False),
    ({"timesWatched": None}, False),
])
def test_item_watched_reads_the_counter_only(state, expected):
    assert library.item_watched({"_id": "tt1", "state": state}) is expected


def test_item_watched_tolerates_junk():
    assert library.item_watched({"_id": "tt1"}) is False
    assert library.item_watched({"_id": "tt1", "state": "x"}) is False
    assert library.item_watched(None) is False


def test_title_verdicts_cover_movies_and_series_with_their_mtime():
    entries = [
        _record("tt1", timesWatched=1),
        _record("tt2", flaggedWatched=1, timesWatched=0),
        # Stremio's rule is the same for every type: a series' counter goes
        # up per episode and `timesWatched > 0` is its check.
        _record("tt3", kind="series", timesWatched=4),
        _record("tt4", kind="series", flaggedWatched=1, timesWatched=0),
        {"_id": "", "type": "movie"},
        {"_id": "tt5"},
        "junk",
    ]
    assert library.title_verdicts(entries) == {
        "tt1": (True, NOW_ISO), "tt2": (False, NOW_ISO),
        "tt3": (True, NOW_ISO), "tt4": (False, NOW_ISO),
    }
    assert library.title_verdicts(None) == {}


def test_title_verdicts_keeps_removed_records():
    """Removing from the library does not unwatch."""
    removed = _record("tt1", timesWatched=1)
    removed["removed"] = True
    assert library.title_verdicts([removed]) == {"tt1": (True, NOW_ISO)}


@pytest.mark.parametrize("position, expected", [(70000, False), (70001, True), (100000, True), (0, False)])
def test_progress_finished_is_strictly_past_the_threshold(position, expected):
    assert library.progress_finished({"position_ms": position, "duration_ms": 100000}) is expected


@pytest.mark.parametrize("entry", [{"position_ms": 5, "duration_ms": 0}, {}, {"position_ms": "x", "duration_ms": 10}, None])
def test_progress_finished_without_a_duration_is_false(entry):
    assert library.progress_finished(entry) is False


def test_watched_ids_account_flag_wins():
    verdicts = library.title_verdicts([_record("tt1", timesWatched=1)])
    assert library.watched_title_ids(verdicts, []) == frozenset({"tt1"})


def test_watched_ids_stale_flag_without_a_count_is_unwatched():
    """`mark_as_watched(false)` leaves `flaggedWatched` up; upstream reads
    that as unwatched."""
    verdicts = library.title_verdicts([_record("tt1", flaggedWatched=1, timesWatched=0)])
    assert library.watched_title_ids(verdicts, []) == frozenset()


def test_watched_ids_local_finish_counts_before_the_push_lands():
    """Watched in Rivulet, account not yet told (or signed out)."""
    assert library.watched_title_ids({}, [_progress(position=71000)]) == frozenset({"tt1"})
    # Account has an older, unwatched record: the later local sample wins.
    verdicts = library.title_verdicts([_record("tt1", mtime=NOW_ISO, timesWatched=0)])
    assert library.watched_title_ids(verdicts, [_progress(position=71000, updated_at=LATER_ISO)]) == frozenset({"tt1"})


def test_watched_ids_a_newer_unwatched_account_record_beats_a_stale_local_finish():
    """Mark as unwatched: its payload carries a newer `_mtime` than the
    100% sample local progress still holds, and must clear the badge."""
    verdicts = library.title_verdicts([_record("tt1", mtime=LATER_ISO, timesWatched=0)])
    assert library.watched_title_ids(verdicts, [_progress(position=100000, updated_at=NOW_ISO)]) == frozenset()
    # Equal stamps: the account is "at least as new".
    assert library.watched_title_ids(verdicts, [_progress(position=100000, updated_at=LATER_ISO)]) == frozenset()


def test_watched_ids_ignores_unfinished_and_malformed_progress():
    entries = [
        _progress("tt1", position=60000),
        _progress("tt2", kind="series", video_id="tt2:1:1", position=60000),
        {"id": 5, "type": "movie", "position_ms": 100000, "duration_ms": 100000},
        {"id": "tt3", "type": "", "position_ms": 100000, "duration_ms": 100000},
        "junk",
    ]
    assert library.watched_title_ids({}, entries) == frozenset()


def test_watched_ids_one_finished_episode_marks_the_series():
    """Stremio's check on a series means at least one episode watched."""
    entries = [
        _progress("tt2", kind="series", video_id="tt2:1:1", position=10000),
        _progress("tt2", kind="series", video_id="tt2:1:2", position=71000),
    ]
    assert library.watched_title_ids({}, entries) == frozenset({"tt2"})


def test_watched_ids_a_newer_account_record_beats_a_stale_episode():
    """Series unmarked in the detail window: the payload is newer than the
    finished episode samples still in local progress."""
    verdicts = library.title_verdicts([_record("tt2", kind="series", mtime=LATER_ISO, timesWatched=0)])
    entries = [_progress("tt2", kind="series", video_id="tt2:1:1", position=100000, updated_at=NOW_ISO)]
    assert library.watched_title_ids(verdicts, entries) == frozenset()
    # An episode finished after the account's word counts again.
    entries.append(_progress("tt2", kind="series", video_id="tt2:1:2", position=100000, updated_at="2020-01-02T00:00:00Z"))
    assert library.watched_title_ids(verdicts, entries) == frozenset({"tt2"})


def test_mark_watched_counts_up_from_a_stale_flag():
    """Flag 1 / times 0 is what an official unmark leaves; marking watched
    again has to make the title watched, not skip the increment."""
    item = {"_id": "tt1", "state": {"flaggedWatched": 1, "timesWatched": 0}}
    marked = library.mark_watched_payload(item, True, now=NOW)
    assert marked["state"]["timesWatched"] == 1
    assert library.item_watched(marked)


def test_newer_verdicts_keeps_the_later_record_per_title():
    older = {"tt1": (True, "2026-05-02T00:00:00Z"), "tt2": (True, "2026-05-01T00:00:00Z")}
    newer = {"tt1": (False, "2026-05-01T00:00:00Z"), "tt2": (False, "2026-05-01T00:00:00Z"),
             "tt3": (True, "")}
    assert library.newer_verdicts(older, newer) == {
        "tt1": (True, "2026-05-02T00:00:00Z"),
        # A tie goes to the later read.
        "tt2": (False, "2026-05-01T00:00:00Z"),
        "tt3": (True, ""),
    }


@pytest.mark.parametrize("percent, ticked", [(None, False), (69, False), (70, True), (100, True)])
def test_an_episode_row_ticks_at_the_printed_watched_threshold(percent, ticked):
    assert library.episode_ticked(percent) is ticked


def test_a_slim_record_gives_the_same_verdict_as_the_full_one():
    full = {"_id": "tt1", "type": "series", "removed": True, "temp": True, "name": "Dune",
            "poster": "p.jpg", "_mtime": "2026-05-01T00:00:00Z",
            "state": {"timesWatched": 2, "flaggedWatched": 0, "watched": "bitfield", "timeOffset": 5}}
    slim = library.slim_library_item(full)
    assert library.title_verdicts([slim]) == library.title_verdicts([full])
    assert "name" not in slim and "watched" not in slim["state"]
    assert library.slim_library_item({"type": "movie"}) is None
    assert library.slim_library_item("junk") is None


# --- stremio-core 0.71 playback semantics (5cddc90a) ------------------------

_EPS = ["tt1:1:1", "tt1:1:2", "tt1:1:3"]


def _series_item(**state):
    item = library.build_library_item(_meta(type="series"), now=NOW)
    item["state"].update({"video_id": "tt1:1:1", **state})
    return item


def test_final_push_past_the_credits_advances_a_series_to_the_next_video():
    item = _series_item(timeWatched=80000, overallTimeWatched=100000, flaggedWatched=1, timesWatched=1,
                        timeOffset=70000, duration=100000)
    merged = library.merge_playback(
        item, 95000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=30000,
        final=True, progressed=True, next_video_id="tt1:1:2",
    )
    state = merged["state"]
    assert state["video_id"] == "tt1:1:2"
    assert state["timeOffset"] == library.ADVANCED_OFFSET_MS == 1
    assert state["timeWatched"] == 0 and state["flaggedWatched"] == 0
    # 80000 + the 25000 played since the last sample, folded on top of 100000 + 25000.
    assert state["overallTimeWatched"] == 125000 + 105000
    assert state["timesWatched"] == 1
    assert state["duration"] == 100000  # advance_to_video leaves it, as upstream does


def test_final_push_past_the_credits_of_a_movie_or_last_episode_only_zeroes_the_offset():
    item = _series_item(timeOffset=70000, duration=100000)
    merged = library.merge_playback(
        item, 95000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=30000, final=True, progressed=True,
    )
    assert merged["state"]["video_id"] == "tt1:1:1"
    assert merged["state"]["timeOffset"] == 0


@pytest.mark.parametrize("kwargs", [
    {"final": False, "progressed": True},                 # a periodic sample
    {"final": True, "progressed": False},                 # playback never moved
    {"final": True, "progressed": True, "failed": True},  # playback failed
])
def test_no_credits_advance_unless_a_final_push_of_progressed_playback_that_did_not_fail(kwargs):
    item = _series_item(timeOffset=70000, duration=100000)
    merged = library.merge_playback(
        item, 95000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=30000,
        next_video_id="tt1:1:2", **kwargs,
    )
    assert merged["state"]["video_id"] == "tt1:1:1"
    assert merged["state"]["timeOffset"] == 95000


def test_final_push_at_exactly_ninety_percent_is_not_past_the_credits():
    item = _series_item(timeOffset=80000, duration=100000)
    merged = library.merge_playback(
        item, 90000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=10000,
        final=True, progressed=True, next_video_id="tt1:1:2",
    )
    assert merged["state"]["timeOffset"] == 90000


def test_the_credits_decision_reads_the_final_sample_not_the_retained_offset():
    """The account reached 95% in an earlier session; this one jumped back and
    stopped at 20%. The offset is retained (a backward seek never lowers it),
    but the playback did not end in the credits."""
    item = _series_item(timeOffset=95000, duration=100000, flaggedWatched=1, timesWatched=1)
    merged = library.merge_playback(
        item, 20000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=30000,
        final=True, progressed=True, next_video_id="tt1:1:2",
    )
    assert merged["state"]["video_id"] == "tt1:1:1"
    assert merged["state"]["timeOffset"] == 95000


def test_a_forward_seek_between_samples_is_not_watched_time_but_moves_the_offset():
    item = _series_item(timeOffset=10000, duration=100000, timeWatched=10000, overallTimeWatched=10000)
    merged = library.merge_playback(item, 80000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=30000)
    state = merged["state"]
    assert state["timeOffset"] == 80000 and state["duration"] == 100000
    assert state["timeWatched"] == 10000 and state["overallTimeWatched"] == 10000
    assert state["flaggedWatched"] == 0  # 80% of the file reached by seeking is not a watch


def test_playback_at_the_clock_rate_between_samples_is_fully_counted():
    item = _series_item(timeOffset=10000, duration=100000)
    merged = library.merge_playback(item, 100000 - 10000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=80000)
    assert merged["state"]["timeWatched"] == 80000


def test_playback_speed_widens_the_wall_clock_cap():
    item = _series_item(timeOffset=10000, duration=100000)
    merged = library.merge_playback(item, 70000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=30000, speed=2)
    assert merged["state"]["timeWatched"] == 60000


def test_the_resume_point_of_a_rewound_record_is_not_watched_time():
    """An account record at offset 0 (dismissed, or marked watched) resumed
    from a local position: the jump from 0 to the resume point is a seek."""
    item = _series_item(timeOffset=0, duration=100000)
    merged = library.merge_playback(item, 40000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=3000)
    assert merged["state"]["timeOffset"] == 40000
    assert merged["state"]["timeWatched"] == 0


def test_without_an_elapsed_the_previous_sample_is_the_records_last_watched():
    item = _series_item(timeOffset=10000, duration=100000)  # lastWatched == NOW
    seek = library.merge_playback(item, 80000, 100000, video_id="tt1:1:1", now=LATER)  # 5 min later
    assert seek["state"]["timeWatched"] == 70000  # 70 s of play fit in 300 s of clock
    instant = library.merge_playback(item, 80000, 100000, video_id="tt1:1:1", now=NOW)
    assert instant["state"]["timeWatched"] == 0


def test_the_watched_flag_sets_the_played_episodes_bit_in_state_watched():
    item = _series_item(timeOffset=60000, duration=100000, timeWatched=60000)
    merged = library.merge_playback(
        item, 75000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=15000, video_ids=_EPS,
    )
    state = merged["state"]
    assert state["flaggedWatched"] == 1
    assert watchedbitfield.watched_video_ids(state["watched"], _EPS) == {"tt1:1:1"}


def test_the_watched_flag_keeps_the_other_episodes_bits():
    marked = watchedbitfield.set_all_watched(None, _EPS[:2], True)
    item = _series_item(timeOffset=60000, duration=100000, timeWatched=60000, watched=marked)
    merged = library.merge_playback(
        item, 75000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=15000, video_ids=_EPS,
    )
    assert watchedbitfield.watched_video_ids(merged["state"]["watched"], _EPS) == {"tt1:1:1", "tt1:1:2"}


def test_the_watched_flag_leaves_the_bitmap_alone_when_the_list_would_cut_marks_off():
    """A partial list (the played episode and the anchor, not the earlier
    episodes) would shift the bitmap and drop the earlier marks."""
    marked = watchedbitfield.set_all_watched(None, _EPS, True)
    item = _series_item(timeOffset=60000, duration=100000, timeWatched=60000, watched=marked, video_id="tt1:1:2")
    merged = library.merge_playback(
        item, 75000, 100000, video_id="tt1:1:2", now=LATER, elapsed_ms=15000, video_ids=_EPS[1:],
    )
    assert merged["state"]["flaggedWatched"] == 1
    assert merged["state"]["watched"] == marked


def test_the_watched_flag_leaves_an_untrusted_bitfield_untouched():
    item = _series_item(timeOffset=60000, duration=100000, timeWatched=60000, watched="gone:3:eJxjYAAAAAIAAQ==")
    merged = library.merge_playback(
        item, 75000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=15000, video_ids=_EPS,
    )
    assert merged["state"]["flaggedWatched"] == 1
    assert merged["state"]["watched"] == "gone:3:eJxjYAAAAAIAAQ=="


def test_the_watched_flag_without_known_video_ids_leaves_state_watched_alone():
    item = _series_item(timeOffset=60000, duration=100000, timeWatched=60000)
    merged = library.merge_playback(item, 75000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=15000)
    assert merged["state"]["flaggedWatched"] == 1
    assert merged["state"]["watched"] is None


def test_a_temp_record_never_watched_is_removed_and_a_removed_record_is_temp():
    """player.rs:775-779."""
    temp_only = _series_item()
    temp_only["removed"], temp_only["temp"] = False, True
    merged = library.merge_playback(temp_only, 1000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=1000)
    assert (merged["removed"], merged["temp"]) == (True, True)

    removed_only = _series_item()
    removed_only["removed"], removed_only["temp"] = True, False
    merged = library.merge_playback(removed_only, 1000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=1000)
    assert (merged["removed"], merged["temp"]) == (True, True)


def test_a_library_record_stays_in_the_library_while_it_plays():
    item = _series_item()
    item["removed"], item["temp"] = False, False
    merged = library.merge_playback(item, 1000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=1000)
    assert (merged["removed"], merged["temp"]) == (False, False)


def test_a_temp_record_that_was_watched_is_not_removed():
    item = _series_item(timesWatched=1)
    item["removed"], item["temp"] = False, True
    merged = library.merge_playback(item, 1000, 100000, video_id="tt1:1:1", now=LATER, elapsed_ms=1000)
    assert (merged["removed"], merged["temp"]) == (False, True)


def test_marking_watched_rewinds_the_offset_and_stamps_last_watched():
    item = _series_item(timeOffset=42000, duration=100000)
    watched = library.mark_watched_payload(item, True, now=LATER)
    assert watched["state"]["timeOffset"] == 0
    assert watched["state"]["lastWatched"] == LATER_ISO
    assert watched["state"]["timesWatched"] == 1


def test_marking_unwatched_keeps_the_offset_and_last_watched():
    item = _series_item(timeOffset=42000, duration=100000, timesWatched=1)
    unwatched = library.mark_watched_payload(item, False, now=LATER)
    assert unwatched["state"]["timeOffset"] == 42000
    assert unwatched["state"]["lastWatched"] == NOW_ISO


def test_rewind_item_zeroes_only_the_offset():
    item = _series_item(timeOffset=42000, duration=100000, timesWatched=2)
    rewound = library.rewind_item(item, now=LATER)
    assert rewound["state"] == {**item["state"], "timeOffset": 0}
    assert rewound["_mtime"] == LATER_ISO


def test_an_advanced_record_is_not_a_local_resume_entry():
    item = _series_item(video_id="tt1:1:2", timeOffset=1, duration=100000)
    item["name"] = "Show"
    assert library.progress_from_library_item(item) is None


# --- credits_reached with a known credits start ------------------------------


@pytest.mark.parametrize('position,outro,expected', [
    (50000, None, False),                 # ratio only: 50 % of 100 s
    (91000, None, True),
    (90000, None, False),                 # strictly past the ratio
    (70000, 70000, True),
    (67000, 70000, True),                 # within the tolerance
    (66999, 70000, False),
    (95000, 70000, True),                 # the ratio still applies past the credits
    (50000, 95000, False),                # a late outro never un-finishes what the ratio finished ...
    (91000, 95000, True),                 # ... so it can only make finishing easier
])
def test_credits_reached_with_and_without_an_outro_start(position, outro, expected):
    assert library.credits_reached(position, 100000, final=True, progressed=True, failed=False,
                                   outro_start_ms=outro) is expected


@pytest.mark.parametrize('kwargs', [
    {'final': False, 'progressed': True, 'failed': False},
    {'final': True, 'progressed': False, 'failed': False},
    {'final': True, 'progressed': True, 'failed': True},
])
def test_an_outro_start_never_overrides_the_other_conditions(kwargs):
    assert library.credits_reached(90000, 100000, outro_start_ms=70000, **kwargs) is False
    assert library.credits_reached(90000, 0, final=True, progressed=True, failed=False, outro_start_ms=0) is False
