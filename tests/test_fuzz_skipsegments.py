# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Property tests for ``lib.skipsegments``: both providers' bodies are
third-party JSON, parsed on a playback's background thread, so nothing here
may raise and whatever survives must pass every sanity rule."""
from hypothesis import given
from hypothesis import strategies as st

from lib import skipsegments as sk
from tests.fuzz_strategies import hostile_json, json_objects, json_values

_durations = st.one_of(st.none(), st.integers(min_value=-10, max_value=10 ** 8))
_numbers = st.one_of(st.integers(min_value=-10 ** 6, max_value=10 ** 8), st.floats(allow_nan=True, allow_infinity=True),
                     st.booleans(), st.text(max_size=3), st.none())


def _skipdb_bodies():
    entry = st.fixed_dictionaries({
        'start_ms': _numbers, 'end_ms': _numbers,
        'match': st.sampled_from(['exact', 'shifted', 'agnostic', 'out-of-range', 'x']),
    })
    return st.fixed_dictionaries({'segments': st.dictionaries(
        st.sampled_from(['intro', 'recap', 'outro', 'preview']), st.one_of(st.none(), entry))})


def _introdb_bodies():
    entry = st.fixed_dictionaries({'start_ms': _numbers, 'end_ms': _numbers, 'start_sec': _numbers, 'end_sec': _numbers})
    kinds = st.sampled_from(sk.KINDS)
    return st.dictionaries(st.one_of(kinds, kinds.map(lambda k: 'no_' + k)),
                           st.one_of(entry, st.booleans(), st.none()))


@given(st.one_of(hostile_json(_skipdb_bodies()), json_values, json_objects), st.booleans())
def test_parse_skipdb_never_raises(payload, known):
    for segment in sk.parse_skipdb(payload, known).values():
        assert 0 <= segment.start_ms <= 24 * 3600 * 1000 and 0 <= segment.end_ms <= 24 * 3600 * 1000


@given(st.one_of(_introdb_bodies(), json_values, json_objects))
def test_parse_introdb_never_raises(payload):
    sk.parse_introdb(payload)


@given(st.one_of(_skipdb_bodies(), json_values), st.one_of(_introdb_bodies(), json_values),
       _durations, st.booleans())
def test_merged_segments_are_always_valid_and_within_the_duration(skipdb, introdb, duration, movie):
    merged = sk.merge_segments(sk.parse_skipdb(skipdb, bool(duration and duration > 0)),
                               sk.parse_introdb(introdb), duration, movie=movie)
    for kind, segment in merged.items():
        assert segment.kind == kind
        assert segment.end_ms > segment.start_ms
        if kind != 'outro' or 'post_credits' not in merged:
            assert sk.validate(segment, duration)
        else:
            assert segment.end_ms - segment.start_ms >= sk.MIN_SEGMENT_MS
        if duration and duration > 0:
            assert segment.end_ms <= duration + sk.DURATION_TOLERANCE_MS
    if 'post_credits' in merged:
        assert movie and 'outro' in merged and merged['outro'].end_ms <= merged['post_credits'].start_ms
    if not duration or duration <= 0:
        assert 'outro' not in merged and 'post_credits' not in merged


@given(json_values, json_values, _durations, st.booleans())
def test_merge_never_raises_on_arbitrary_input(skipdb, introdb, duration, movie):
    assert isinstance(sk.merge_segments(skipdb, introdb, duration, movie=movie), dict)


@given(json_values)
def test_identity_from_context_never_raises(context):
    result = sk.identity_from_context(context)
    assert result is None or (isinstance(result, tuple) and len(result) == 3)
