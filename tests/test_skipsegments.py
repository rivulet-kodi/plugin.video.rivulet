# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""lib.skipsegments: provider payload parsing, the sanity rules and the
SkipDB/IntroDB merge. Durations are in ms; a 45-minute episode is 2_700_000."""
import pytest

from lib import skipsegments as sk
from lib.skipsegments import Segment

DUR = 45 * 60 * 1000


def _skipdb(kind, start, end, match='exact'):
    return {'segments': {kind: {'start_ms': start, 'end_ms': end, 'match': match}}}


def _seg(kind, start, end, source=sk.SOURCE_SKIPDB, quality=sk.QUALITY_EXACT):
    return Segment(kind, start, end, source, quality)


# -- SkipDB parsing ----------------------------------------------------------


@pytest.mark.parametrize('match', ['exact', 'shifted'])
def test_parse_skipdb_keeps_release_matched_segments(match):
    got = sk.parse_skipdb(_skipdb('intro', 1000, 61000, match), True)
    assert got == {'intro': _seg('intro', 1000, 61000, quality=match)}


def test_parse_skipdb_agnostic_only_without_a_known_duration():
    payload = _skipdb('intro', 1000, 61000, 'agnostic')
    assert sk.parse_skipdb(payload, True) == {}
    assert sk.parse_skipdb(payload, False)['intro'].quality == sk.QUALITY_AGNOSTIC


@pytest.mark.parametrize('payload', [
    _skipdb('intro', 1000, 61000, 'out-of-range'),
    _skipdb('intro', 1000, 61000, 'nonsense'),
    _skipdb('intro', 0, 0),
    _skipdb('intro', -5, 61000),
    _skipdb('intro', 'a', 61000),
    _skipdb('intro', True, 61000),
    _skipdb('intro', float('nan'), 61000),
    _skipdb('intro', 1000, float('inf')),
    _skipdb('intro', 1000, 10 ** 12),
    _skipdb('preview', 1000, 61000),
    {'segments': {'intro': None}},
    {'segments': []},
    {'segments': 'x'},
    [], None, 'x', 5,
])
def test_parse_skipdb_rejects(payload):
    assert sk.parse_skipdb(payload, True) == {}


# -- IntroDB parsing -----------------------------------------------------------


def test_parse_introdb_reads_ms_and_falls_back_to_seconds():
    got = sk.parse_introdb({
        'intro': {'start_ms': 1000, 'end_ms': 61000, 'start_sec': 9, 'end_sec': 9},
        'outro': {'start_sec': 2500, 'end_sec': 2600},
    })
    assert got['intro'] == _seg('intro', 1000, 61000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert (got['outro'].start_ms, got['outro'].end_ms) == (2500000, 2600000)


def test_parse_introdb_no_flag_means_nothing_to_skip():
    payload = {'intro': {'start_ms': 1000, 'end_ms': 61000}, 'no_intro': True,
               'recap': {'start_ms': 1000, 'end_ms': 61000}, 'no_recap': False}
    assert list(sk.parse_introdb(payload)) == ['recap']


@pytest.mark.parametrize('payload', [
    {'intro': {'start_ms': True, 'end_ms': 61000}},
    {'intro': {'start_ms': 'x', 'end_ms': 61000}},
    {'intro': {'start_ms': 0, 'end_ms': 0}},
    {'intro': {'start_ms': float('nan'), 'end_ms': 5}},
    {'intro': {'start_ms': 1, 'end_ms': 10 ** 15}},
    {'intro': 'x'}, {'intro': None}, [], None, 'x',
])
def test_parse_introdb_rejects(payload):
    assert sk.parse_introdb(payload) == {}


# -- validate ------------------------------------------------------------------


@pytest.mark.parametrize('segment,ok', [
    (_seg('intro', 10000, 70000), True),
    (_seg('intro', 10000, 10000), False),
    (_seg('intro', 20000, 10000), False),
    (_seg('intro', 10000, 14999), False),          # under 5 s
    (_seg('intro', 10000, 15000), True),
    (_seg('intro', 0, 300000), True),
    (_seg('intro', 0, 300001), False),             # over 5 min
    (_seg('recap', 0, 300001), False),
    (_seg('intro', DUR * 0.4 + 1000, DUR * 0.4 + 60000), False),   # starts late
    (_seg('intro', DUR - 30000, DUR + 5000), False),
    (_seg('intro', 10000, DUR + 5001), False),     # beyond duration + tolerance
    (_seg('outro', DUR - 120000, DUR), True),
    (_seg('outro', DUR - 120000, DUR + 5000), True),
    (_seg('outro', DUR - 120000, DUR + 5001), False),
    (_seg('outro', DUR * 0.6 - 1000, DUR), False),  # starts early
    (_seg('outro', DUR * 0.6, DUR * 0.6 + 900000), True),
    (_seg('outro', DUR * 0.6, DUR * 0.6 + 900001), False),  # over 15 min
])
def test_validate_with_a_known_duration(segment, ok):
    assert sk.validate(segment, DUR) is ok


def test_validate_without_a_duration_fails_closed():
    assert sk.validate(_seg('outro', 2000000, 2100000), 0) is False
    assert sk.validate(_seg('post_credits', 2000000, 2100000), None) is False
    assert sk.validate(_seg('intro', 10000, 70000), 0) is True
    # The IntroDB movie "intro" at 2h05m seen in the wild.
    assert sk.validate(_seg('intro', 7512000, 7600000), 0) is False


# -- merge ---------------------------------------------------------------------


def _merge(skipdb, introdb, duration=DUR, movie=False):
    return sk.merge_segments(skipdb, introdb, duration, movie=movie)


def test_merge_skipdb_wins_when_matched_even_if_introdb_disagrees():
    a = _seg('intro', 10000, 70000)
    b = _seg('intro', 30000, 95000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({'intro': a}, {'intro': b}) == {'intro': a}


def test_merge_agreeing_providers_keep_skipdb():
    a = _seg('intro', 10000, 70000)
    b = _seg('intro', 15000, 78000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({'intro': a}, {'intro': b}) == {'intro': a}


def test_merge_disagreement_with_agnostic_skipdb_drops_the_kind():
    a = _seg('intro', 10000, 70000, quality=sk.QUALITY_AGNOSTIC)
    b = _seg('intro', 30000, 95000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({'intro': a}, {'intro': b}, duration=0) == {}


def test_merge_disagreement_over_ten_seconds_on_either_end():
    a = _seg('intro', 10000, 70000, quality=sk.QUALITY_AGNOSTIC)
    near = _seg('intro', 20000, 80000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)  # exactly 10 s: agrees
    far_end = _seg('intro', 10000, 80001, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({'intro': a}, {'intro': near}, duration=0) == {'intro': a._replace(quality='corroborated')}
    assert _merge({'intro': a}, {'intro': far_end}, duration=0) == {}


def test_merge_introdb_fills_what_skipdb_lacks():
    b = _seg('recap', 5000, 50000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({}, {'recap': b}) == {'recap': b}


def test_merge_invalid_skipdb_segment_counts_as_missing():
    bad = _seg('intro', 10000, 12000)  # too short
    good = _seg('intro', 20000, 80000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({'intro': bad}, {'intro': good}) == {'intro': good}


def test_merge_drops_invalid_introdb_segments():
    late = _seg('intro', DUR // 2, DUR // 2 + 60000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({}, {'intro': late}) == {}


def test_merge_post_credits_only_for_movies_with_an_outro():
    outro = _seg('outro', DUR - 300000, DUR, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    post = _seg('post_credits', DUR - 60000, DUR, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    episode = _merge({}, {'outro': outro, 'post_credits': post})
    assert 'post_credits' not in episode and episode['outro'] == outro
    movie = _merge({}, {'outro': outro, 'post_credits': post}, movie=True)
    assert movie['post_credits'] == post
    assert movie['outro'].end_ms == post.start_ms  # credits stop where the scene begins
    assert 'post_credits' not in _merge({}, {'post_credits': post}, movie=True)


def test_merge_post_credits_squeezing_the_outro_below_minimum_drops_it():
    outro = _seg('outro', DUR - 300000, DUR, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    post = _seg('post_credits', DUR - 298000, DUR, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert 'outro' not in _merge({}, {'outro': outro, 'post_credits': post}, movie=True)


@pytest.mark.parametrize('skipdb,introdb', [(None, None), ('x', 5), ([], {'intro': 1}), ({'intro': 'x'}, {'outro': None})])
def test_merge_never_raises_on_nonsense(skipdb, introdb):
    assert _merge(skipdb, introdb) == {}


def test_outro_start_ms():
    assert sk.outro_start_ms({}) is None
    assert sk.outro_start_ms(None) is None
    assert sk.outro_start_ms({'outro': _seg('outro', 5, 10)}) == 5


# -- identity ------------------------------------------------------------------


@pytest.mark.parametrize('context,expected', [
    ({'type': 'series', 'id': 'tt0903747', 'video_id': 'tt0903747:5:14'}, ('tt0903747', 5, 14)),
    ({'type': 'movie', 'id': 'tt0371746', 'video_id': None}, ('tt0371746', None, None)),
    ({'type': 'series', 'id': 'tt0903747', 'video_id': 'tt0000001:5:14'}, None),
    ({'type': 'series', 'id': 'tt0903747', 'video_id': 'tt0903747:x:14'}, None),
    ({'type': 'series', 'id': 'tt0903747', 'video_id': 'tt0903747:5:0'}, None),
    ({'type': 'series', 'id': 'kitsu:1', 'video_id': 'kitsu:1:1:2'}, None),
    ({'type': 'tv', 'id': 'tt0903747'}, None),
    ({'type': 'movie', 'id': 'tt0371746', 'live': True}, None),
    ({'type': 'movie', 'id': 'bad'}, None),
    (None, None), ('x', None),
])
def test_identity_from_context(context, expected):
    assert sk.identity_from_context(context) == expected


def test_agreement_corroborates_an_unmatched_skipdb_segment_only():
    agnostic = _seg('outro', DUR - 300000, DUR - 10000, quality=sk.QUALITY_AGNOSTIC)
    exact = _seg('outro', DUR - 300000, DUR - 10000)
    close = _seg('outro', DUR - 298000, DUR - 12000, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    assert _merge({'outro': agnostic}, {'outro': close})['outro'].quality == 'corroborated'
    assert _merge({'outro': exact}, {'outro': close})['outro'].quality == 'exact'
    assert sk.trusted_outro_start_ms(_merge({}, {'outro': close})) is None          # IntroDB alone
    assert sk.trusted_outro_start_ms(_merge({'outro': agnostic}, {})) is None       # unmatched SkipDB alone
    assert sk.trusted_outro_start_ms(_merge({'outro': agnostic}, {'outro': close})) == agnostic.start_ms
    assert sk.trusted_outro_start_ms(_merge({'outro': exact}, {})) == exact.start_ms
    assert sk.trusted_outro_start_ms({}) is None and sk.trusted_outro_start_ms(None) is None


def test_outro_start_boundary_is_exactly_sixty_percent():
    start = int(DUR * 0.6)
    end = start + 600000
    assert sk.validate(_seg('outro', start, end), DUR) is True
    assert sk.validate(_seg('outro', start - 1, end), DUR) is False


def test_post_credits_not_after_the_outro_start_is_dropped_and_leaves_the_outro_alone():
    outro = _seg('outro', DUR - 300000, DUR, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
    for start in (DUR - 300000, DUR - 200000 - 100000 - 1000):
        post = _seg('post_credits', start, DUR, sk.SOURCE_INTRODB, sk.QUALITY_UNVERIFIED)
        got = _merge({}, {'outro': outro, 'post_credits': post}, movie=True)
        assert got == {'outro': outro}
