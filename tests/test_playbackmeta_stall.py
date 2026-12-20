# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Stall classification and resume-window estimation in lib.ui.playbackmeta.

Kodi announces a stream whose data ran dry (its cache read gives up after
10 s) with the same `onPlayBackEnded()` a finished file produces; these pure
helpers decide which one it was and where a replay should buffer.
"""
from lib.ui.playbackmeta import (
    STALL_SLACK_SECONDS,
    resume_byte_estimate,
    resume_window_start,
    stall_point,
    stall_resume_ms,
)

MIB = 1024 * 1024


def test_an_end_near_the_total_is_not_a_stall():
    assert stall_point(2590.0, 2600.0) is None  # credits skipped, a few seconds short
    assert stall_point(2600.0, 2600.0) is None


def test_an_end_exactly_at_the_slack_is_not_a_stall_but_one_second_past_it_is():
    assert stall_point(2600.0 - STALL_SLACK_SECONDS, 2600.0) is None
    assert stall_point(2600.0 - STALL_SLACK_SECONDS - 1, 2600.0) == (2539000, 2600000)


def test_the_reported_37_percent_end_is_a_stall_with_its_point_in_milliseconds():
    assert stall_point(2656.4, 7200.0) == (2656400, 7200000)


def test_a_stall_at_the_very_start_still_counts():
    assert stall_point(0.0, 3000.0) == (0, 3000000)


def test_unknown_or_unreadable_samples_are_never_a_stall():
    for position, total in ((None, 3000.0), (100.0, None), (100.0, 0), (100.0, -5.0), (-1.0, 3000.0),
                            ('x', 3000.0), (100.0, 'y'), (float('nan'), 3000.0), (100.0, float('nan')),
                            (100.0, float('inf')), (float('inf'), 3000.0), (float('-inf'), 3000.0)):
        assert stall_point(position, total) is None, (position, total)


def test_a_replay_restarts_a_few_seconds_before_the_stall_and_never_before_zero():
    assert stall_resume_ms(2656400) == 2651400
    assert stall_resume_ms(3000) == 0
    assert stall_resume_ms(0) == 0


def test_the_resume_window_starts_a_quarter_window_before_the_estimated_offset():
    # Resume at 25% of a 1000 MiB file: estimate 250 MiB, window 20 MiB.
    start = resume_window_start(1000 * MIB, 600_000, 2_400_000, 20 * MIB)
    assert start == 250 * MIB - 5 * MIB


def test_the_resume_window_is_clamped_inside_the_file():
    assert resume_window_start(100 * MIB, 999_000, 1_000_000, 20 * MIB) == 80 * MIB  # near the end
    assert resume_window_start(100 * MIB, 1_000, 1_000_000, 20 * MIB) == 0  # near the start
    assert resume_window_start(10 * MIB, 500_000, 1_000_000, 20 * MIB) == 0  # window larger than the file
    assert resume_window_start(100 * MIB, 2_000_000, 1_000_000, 20 * MIB) == 80 * MIB  # position past duration


def test_the_resume_window_is_unknown_without_a_length_duration_or_position():
    for args in ((None, 1, 1, 1), (0, 1, 1, 1), (100, 0, 1, 1), (100, 1, 0, 1), (100, 1, 1, 0), ('x', 1, 1, 1)):
        assert resume_window_start(*args) is None, args


def test_a_sample_below_the_resume_floor_is_judged_at_the_floor():
    # The resume seek had not happened when the clock was read: 0 s, floor 44:16.
    assert stall_point(0.0, 7200.0, floor_s=2656.685) == (2656685, 7200000)
    assert stall_point(3000.0, 7200.0, floor_s=2656.685) == (3000000, 7200000)  # a later sample stands
    assert stall_point(0.0, 7200.0) == (0, 7200000)  # no floor: start over


def test_a_floor_never_turns_an_unreadable_sample_into_a_stall_and_a_floor_past_the_slack_is_an_end():
    assert stall_point(-1.0, 7200.0, floor_s=100.0) is None
    assert stall_point(float('nan'), 7200.0, floor_s=100.0) is None
    assert stall_point(0.0, 7200.0, floor_s=7190.0) is None  # the point itself is within the slack of the end
    assert stall_point(100.0, 7200.0, floor_s=float('inf')) == (100000, 7200000)  # an unusable floor is ignored


def test_the_byte_estimate_is_the_constant_bitrate_offset_of_the_position():
    assert resume_byte_estimate(1000 * MIB, 600_000, 2_400_000) == 250 * MIB
    assert resume_byte_estimate(1000 * MIB, 9_000_000, 2_400_000) == 1000 * MIB  # past the duration: the end
    assert resume_byte_estimate(0, 600_000, 2_400_000) is None
    assert resume_byte_estimate(1000 * MIB, 0, 2_400_000) is None
    assert resume_byte_estimate(None, 600_000, 2_400_000) is None
