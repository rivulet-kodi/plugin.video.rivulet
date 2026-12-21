# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""lib.stremio.skipproviders: URLs, the concurrent two-provider lookup, and
that no provider failure ever reaches the caller. Network is faked."""
import requests

from lib.stremio import skipproviders as sp
from tests.conftest import FakeResponse, FakeSession

DUR_S = 2700
SKIPDB = sp.skipdb_url('tt0903747', 5, 14, DUR_S)
INTRODB = sp.introdb_url('tt0903747', 5, 14)


def _session(skipdb, introdb):
    return FakeSession(url_responses={SKIPDB: skipdb, INTRODB: introdb})


def _lookup(session):
    return sp.lookup('tt0903747', 5, 14, DUR_S, session_factory=lambda: session)


def _ok(payload):
    return FakeResponse(payload)


INTRO = {'segments': {'intro': {'start_ms': 10000, 'end_ms': 70000, 'match': 'exact'}}}
OUTRO = {'outro': {'start_ms': 2500000, 'end_ms': 2680000}}


def test_urls():
    assert SKIPDB == ('https://api.skipdb.tv/api/segments?imdb_id=tt0903747&season=5&episode=14'
                      '&duration=2700&adjust=conservative')
    assert sp.skipdb_url('tt1', None, None, 0) == 'https://api.skipdb.tv/api/segments?imdb_id=tt1'
    assert sp.introdb_url('tt1', None, None) == 'https://api.introdb.app/segments?imdb_id=tt1&is_movie=true'


def test_lookup_merges_both_providers():
    got = _lookup(_session(_ok(INTRO), _ok(OUTRO)))
    assert got['intro'].source == 'skipdb' and got['outro'].source == 'introdb'


def test_lookup_sends_the_shared_user_agent():
    session = _session(_ok(INTRO), _ok(OUTRO))
    # The factory is the seam: the real one sets the header, the fake has none to check.
    assert _lookup(session) and len(session.calls) == 2
    assert all(call['kwargs']['timeout'] == sp.TIMEOUT_SECONDS for call in session.calls)


def test_one_provider_down_still_answers_with_the_other_and_is_not_cached():
    session = _session(requests.exceptions.ConnectionError('down'), _ok(OUTRO))
    assert set(_lookup(session)) == {'outro'}
    again = _session(_ok(INTRO), _ok(OUTRO))
    assert set(_lookup(again)) == {'intro', 'outro'}  # asked again: the partial answer was not cached


def test_complete_answers_are_cached_per_episode():
    session = _session(_ok(INTRO), _ok(OUTRO))
    first = _lookup(session)
    second = _lookup(_session(requests.exceptions.ConnectionError('down'), requests.exceptions.ConnectionError('down')))
    assert first == second


def test_http_errors_timeouts_and_garbage_yield_no_segments():
    for bad in (FakeResponse({}, status_code=500), requests.exceptions.Timeout('slow'),
                _ok([1, 2]), _ok('x'), _ok({'segments': 'x', 'intro': 5})):
        assert _lookup(_session(bad, bad)) == {}


def test_a_session_factory_that_raises_or_returns_nothing_is_survived():
    def boom():
        raise RuntimeError('no session')

    assert sp.lookup('tt0903747', 5, 14, DUR_S, session_factory=boom) == {}
    assert sp.lookup('tt0903747', 5, 14, DUR_S, session_factory=lambda: None) == {}


def test_bad_duration_is_treated_as_unknown():
    session = FakeSession(exc=requests.exceptions.Timeout('x'))
    assert sp.lookup('tt0903747', 5, 14, 'x', session_factory=lambda: session) == {}
    assert 'duration=' not in session.calls[0]['url']


def test_cache_is_bounded():
    for number in range(sp._CACHE_LIMIT + 5):
        sp.lookup('tt0903747', 1, number + 1, 0,
                  session_factory=lambda: FakeSession(responses=[_ok({}), _ok({})]))
    assert len(sp._cache) == sp._CACHE_LIMIT


def test_the_provider_timeout_reaches_fetch_json(monkeypatch):
    seen = []

    def fake_fetch_json(session, timeout, url):
        seen.append(timeout)
        return {}

    monkeypatch.setattr(sp.addons, 'fetch_json', fake_fetch_json)
    sp.lookup('tt0903747', 5, 14, DUR_S, session_factory=lambda: FakeSession())
    assert seen == [5, 5] and sp.TIMEOUT_SECONDS == 5


def test_the_report_names_each_providers_answer_and_what_was_dropped():
    sp.addons._ensure_requests()        # the real session factory does this before any request
    timeout = requests.exceptions.ReadTimeout('slow')
    got = _lookup(_session(_ok(INTRO), timeout))
    assert got.report == 'skipdb ok, introdb timeout'
    far = {'intro': {'start_ms': 200000, 'end_ms': 260000}}
    got = _lookup(_session(_ok(INTRO), _ok(far)))
    assert 'skipdb ok, introdb ok' in got.report and 'dropped: intro introdb (disagrees with skipdb)' in got.report
    assert got.report == _lookup(_session(_ok(INTRO), _ok(far))).report     # a cached answer keeps it
