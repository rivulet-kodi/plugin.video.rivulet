"""Property tests for ``resources/s4me_bridge/bridge_helpers.py``: the pure
request-shaping helpers of the Stream4Me bridge, which parse ids, titles and
headers that arrive from Stremio clients, browsers and scraped third-party
channels.
"""
import importlib.util
import os
from types import SimpleNamespace
from urllib.parse import quote, unquote, urlencode

from hypothesis import example, given
from hypothesis import strategies as st

_PATH = os.path.normpath(
    os.path.join(os.path.dirname(__file__), '..', 'resources', 's4me_bridge', 'bridge_helpers.py')
)
_spec = importlib.util.spec_from_file_location('s4me_bridge_helpers_fuzz', _PATH)
bh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bh)

_imdb = st.integers(0, 10 ** 10).map(lambda n: 'tt%07d' % n)
_num = st.integers(0, 10 ** 6)
_junk = st.one_of(st.text(), st.none(), st.integers(), st.binary().map(lambda b: b.decode('latin-1')))


@given(_imdb, st.one_of(st.none(), st.tuples(_num, _num)))
def test_parse_stream_id_round_trips(imdb, se):
    raw = imdb if se is None else '%s:%d:%d' % (imdb, se[0], se[1])
    assert bh.parse_stream_id(raw) == (imdb, se[0] if se else None, se[1] if se else None)
    assert bh.parse_stream_id('  %s\n' % raw) == bh.parse_stream_id(raw)


@given(_imdb, st.one_of(st.none(), st.tuples(_num, _num)), st.booleans())
def test_percent_encoded_id_parses_like_the_raw_one(imdb, se, upper):
    """do_GET unquotes each path segment, so the encoding Rivulet sends
    (`tt1%3A2%3A3`) must reach the same parse as the raw id."""
    raw = imdb if se is None else '%s:%d:%d' % (imdb, se[0], se[1])
    encoded = quote(raw, safe='')
    if upper:
        encoded = encoded.upper().replace('TT', 'tt')
    assert bh.parse_stream_id(unquote(encoded)) == bh.parse_stream_id(raw)


@given(_junk)
def test_parse_stream_id_is_total_and_well_shaped(value):
    result = bh.parse_stream_id(value) if isinstance(value, (str, type(None))) else None
    if result is not None:
        imdb, season, episode = result
        assert imdb.startswith('tt') and (season is None) == (episode is None)


@given(st.integers(0, 99), st.integers(0, 9999), st.sampled_from(['S%02dE%02d', '%dx%02d', 'T%02dE%02d', 's%02d.e%02d']),
       st.text(alphabet='abc .', max_size=8), st.text(alphabet='abc .', max_size=8))
def test_season_episode_from_title_finds_a_formatted_marker(season, episode, fmt, pre, post):
    title = '%s %s %s' % (pre.replace('x', ''), fmt % (season, episode), post)
    assert bh.season_episode_from_title(title) == (season, episode)


@given(st.text())
def test_season_episode_from_title_is_total_and_non_negative(title):
    found = bh.season_episode_from_title(title)
    assert found is None or (found[0] >= 0 and found[1] >= 0)


_hdr_name = st.from_regex(r'[A-Za-z][A-Za-z-]{0,12}', fullmatch=True)
_hdr_value = st.text(max_size=30)


@given(st.from_regex(r'https?://[a-z0-9./_-]{1,30}', fullmatch=True),
       st.dictionaries(_hdr_name, _hdr_value, max_size=5))
def test_split_kodi_url_round_trips_headers(url, headers):
    raw = url + '|' + urlencode(headers) if headers else url
    assert bh.split_kodi_url(raw) == (url, headers)


@example('|')
@example('http://x|&&=&')
@given(st.one_of(st.none(), st.text()))
def test_split_kodi_url_never_raises_and_keeps_the_prefix(raw):
    url, headers = bh.split_kodi_url(raw)
    assert isinstance(headers, dict)
    assert raw is None or raw.startswith(url)
    assert '|' not in url


@given(st.one_of(st.none(), st.text(max_size=40)), st.integers(1, 65535))
def test_host_allowed_only_for_the_bridges_own_loopback_name(host, port):
    allowed = bh.host_allowed(host, port)
    if allowed:
        assert host.strip().lower() in ('127.0.0.1:%d' % port, 'localhost:%d' % port)


@given(st.integers(1, 65535), st.integers(1, 65535), st.text(alphabet=' \t', max_size=2))
def test_host_allowed_pins_the_port(port, other, pad):
    assert bh.host_allowed('%s127.0.0.1:%d%s' % (pad, port, pad), port)
    assert bh.host_allowed('LOCALHOST:%d' % port, port)
    assert bh.host_allowed('127.0.0.1:%d' % other, port) == (other == port)
    for bad in ('127.0.0.1', '127.0.0.1:%d.evil.com' % port, 'evil.com:%d' % port, '127.0.0.1:0%d' % port):
        assert not bh.host_allowed(bad, port)


@given(st.one_of(st.none(), st.text(max_size=60)))
def test_origin_checks_agree_and_none_means_non_browser(origin):
    assert bh.origin_allowed(origin) == (origin is None or origin in bh.ALLOWED_ORIGINS)
    assert (bh.cors_allow_origin(origin) is not None) == (origin in bh.ALLOWED_ORIGINS)
    if bh.cors_allow_origin(origin) is not None:
        assert bh.origin_allowed(origin)


@given(st.text(max_size=60), st.sampled_from(['file', 'plugin', 'smb', 'javascript', 'ftp', 'data']))
def test_is_stream_url_rejects_non_stream_schemes(rest, scheme):
    assert not bh.is_stream_url('%s:%s' % (scheme, rest))
    assert not bh.is_stream_url(' %s://%s' % (scheme.upper(), rest))


@given(st.sampled_from(['http', 'HTTPS', 'magnet']), st.text(max_size=30))
def test_is_stream_url_accepts_stream_schemes(scheme, rest):
    assert bh.is_stream_url(' %s:%s' % (scheme, rest))


@given(st.one_of(st.none(), st.integers(), st.lists(st.integers())))
def test_is_stream_url_non_strings_are_never_streams(value):
    assert not bh.is_stream_url(value)


@given(st.text(max_size=20), st.one_of(st.none(), st.text(max_size=60)))
def test_is_servable_torrent_needs_a_magnet(server, url):
    if server == 'torrent':
        assert bh.is_servable(server, url) == (url or '').startswith('magnet:')
    else:
        assert bh.is_servable(server, url)


_label_value = st.one_of(st.none(), st.integers(0, 3000), st.text(max_size=6), st.booleans())
_title_value = st.one_of(st.none(), st.text(max_size=12))
_labels = st.fixed_dictionaries({}, optional={
    'tmdb_id': _label_value, 'title': _title_value, 'originaltitle': _title_value, 'year': _label_value,
})


@given(st.one_of(st.none(), _labels), _label_value, _title_value, _label_value)
def test_result_matches_is_total_and_tmdb_conflict_is_decisive(labels, tmdb, title, year):
    result = bh.result_matches(labels, tmdb, title, year)
    assert isinstance(result, bool)
    cand = (labels or {}).get('tmdb_id')
    if cand and tmdb and not bh.tmdb_id_matches(cand, tmdb):
        assert result is False


@given(st.integers(1, 10 ** 6), st.text(alphabet='abcde ', min_size=1, max_size=15), st.integers(1900, 2100))
def test_result_matches_is_reflexive_on_tmdb_and_title(tmdb, title, year):
    if not bh.normalize_title(title):
        return
    assert bh.result_matches({'tmdb_id': tmdb}, str(tmdb), None, None)
    assert bh.result_matches({'title': title, 'year': year}, None, title.upper(), str(year))


_ep_field = st.one_of(st.none(), st.just(''), st.integers(0, 40), st.text(max_size=4))
_episode = st.builds(
    lambda s, e, title, labels: SimpleNamespace(season=s, episode=e, title=title, infoLabels=labels),
    _ep_field, _ep_field, st.text(max_size=20),
    st.one_of(st.none(), st.fixed_dictionaries({}, optional={'season': _ep_field, 'episode': _ep_field})),
)


@given(st.one_of(st.none(), st.lists(_episode, max_size=6)), _ep_field, _ep_field)
def test_pick_episode_returns_a_member_of_the_list_or_none(episodes, season, episode):
    picked = bh.pick_episode(episodes, season, episode)
    assert picked is None or any(picked is e for e in episodes)


@given(st.lists(_episode, max_size=4), st.integers(0, 40), st.integers(0, 40), st.booleans())
def test_pick_episode_finds_an_explicit_season_and_episode(noise, season, episode, as_text):
    target = SimpleNamespace(season=str(season) if as_text else season, episode=episode, title='', infoLabels={})
    picked = bh.pick_episode(noise + [target], str(season) if as_text else season, episode)
    assert picked is not None
    assert bh.pick_episode([target], season + 1, episode) is None
