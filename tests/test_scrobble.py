# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""What a scrobbler add-on (script.trakt) is told about the playing video:
`lib.scrobble.identify` and what `lib.ui.player` publishes from it
(issue #174: episodes were scrobbled as movies of the same name)."""
import json

import pytest

from lib import scrobble
from tests.kodistubs import install_kodi_stubs
from tests.test_player_buffer import _ServerScript, _wire_player_dialogs

IDS = 'script.trakt.ids'
URL = 'https://example.com/a.mp4'


@pytest.fixture
def kodi_stubs():
    """`test_player_buffer.kodi_stubs`, with `lib.ui.uicommon` (which writes
    the window property) bound to the same fakes as the player."""
    with install_kodi_stubs(reload=('lib.ui.compat', 'lib.ui.uicommon', 'lib.ui.player')) as ctx:
        yield _wire_player_dialogs(ctx)


@pytest.mark.parametrize('stype,video_id,alias,meta,expected', [
    ('movie', 'tt0133093', '', {}, ({'imdb': 'tt0133093'}, None, None)),
    ('movie', 'tmdb:603', '', {}, ({'tmdb': 603}, None, None)),
    ('movie', 'tmdb:603', 'tt0133093', {}, ({'imdb': 'tt0133093'}, None, None)),
    ('movie', 'x:1', '', {}, ({}, None, None)),
    ('series', 'tt13875494:1:2', '', {}, ({'imdb': 'tt13875494'}, 1, 2)),
    ('series', 'tmdb:1396:0:3', '', {}, ({'tmdb': 1396}, 0, 3)),
    # A show id with no episode must not go out: script.trakt reads ids
    # without numbers as a movie.
    ('series', 'tt13875494', '', {}, ({}, None, None)),
    # The add-on's own episode ids: numbers from the list, id from the show.
    ('series', 'e7', '', {'id': 'tt1', 'videos': [{'id': 'e7', 'season': '2', 'episode': 7}]},
     ({'imdb': 'tt1'}, 2, 7)),
    # Kitsu numbers per entry: never paired with the IMDb id it names.
    ('series', 'kitsu:9:5', '',
     {'id': 'kitsu:9', 'imdb_id': 'tt2', 'videos': [{'id': 'kitsu:9:5', 'season': 1, 'episode': 5}]},
     ({}, 1, 5)),
    ('series', 'kitsu:9:5', '',
     {'id': 'tt2', 'videos': [{'id': 'kitsu:9:5', 'season': 1, 'episode': 5}]},
     ({}, 1, 5)),
    ('series', 'kitsu:9:5', '', {'id': 'kitsu:9', 'imdb_id': 'tt2'}, ({}, None, None)),
    ('series', 'e1', '', {'id': 'tt1', 'videos': [None, {'id': 'e1', 'season': True, 'episode': 10 ** 30}]},
     ({}, None, None)),
    ('series', 'e1', '', {'id': 'tt1', 'videos': 5}, ({}, None, None)),
    ('channel', 'tt1', '', {}, ({}, None, None)),
])
def test_identify(stype, video_id, alias, meta, expected):
    assert scrobble.identify(stype, video_id, alias, meta) == expected


def _play(ctx, monkeypatch, stype, sid, meta, video_id=None, label=''):
    """Play and return `(info labels, published ids)` as script.trakt sees them."""
    _ServerScript(resolve_url=URL).install(monkeypatch, ctx.player)
    assert ctx.player.play_direct(
        {'url': URL}, stype, sid, item_meta={'label': label, 'meta': meta}, video_id=video_id)
    raw = ctx.env.window_properties.get(10000, {}).get(IDS, '')
    return ctx.env.player_play_calls[-1][1].legacy_info, json.loads(raw) if raw else None


def test_an_episode_is_published_with_its_numbers_and_the_shows_id(kodi_stubs, monkeypatch):
    meta = {'id': 'tt13875494', 'name': 'Tracker', 'releaseInfo': '2024-',
            'videos': [{'id': 'tt13875494:1:2', 'season': 1, 'episode': 2, 'title': 'Missoula'}]}
    info, ids = _play(kodi_stubs, monkeypatch, 'series', 'tt13875494:1:2', meta,
                      video_id='tt13875494:1:2', label='Tracker - S01E02 Missoula')
    assert (info['mediatype'], info['season'], info['episode']) == ('episode', 1, 2)
    assert (info['tvshowtitle'], info['title'], info['year']) == ('Tracker', 'Missoula', 2024)
    assert kodi_stubs.env.player_play_calls[-1][1].getLabel() == 'Tracker - S01E02 Missoula'
    assert ids == {'imdb': 'tt13875494'}


def test_an_episode_keyed_by_tmdb_uses_the_imdb_id_its_meta_names(kodi_stubs, monkeypatch):
    meta = {'id': 'tmdb:1396', 'imdb_id': 'tt0903747', 'name': 'Breaking Bad',
            'videos': [{'id': 'tmdb:1396:5:14', 'season': 5, 'episode': 14}]}
    info, ids = _play(kodi_stubs, monkeypatch, 'series', 'tmdb:1396:5:14', meta)
    assert (info['season'], info['episode'], ids) == (5, 14, {'imdb': 'tt0903747'})


def test_an_episode_without_a_number_carries_no_year(kodi_stubs, monkeypatch):
    """A year and no season is script.trakt's test for a movie."""
    info, ids = _play(kodi_stubs, monkeypatch, 'series', 'x:show', {'id': 'x:show', 'name': 'Tracker', 'year': 2024})
    assert 'year' not in info and 'season' not in info
    assert ids is None


def test_a_title_without_ids_drops_the_previous_titles(kodi_stubs, monkeypatch):
    info, ids = _play(kodi_stubs, monkeypatch, 'movie', 'tt0133093', {'name': 'The Matrix', 'year': 1999})
    assert ids == {'imdb': 'tt0133093'} and info['year'] == 1999
    _info, ids = _play(kodi_stubs, monkeypatch, 'movie', 'x:1', {'name': 'Home video'})
    assert ids is None


def test_a_live_channel_publishes_nothing(kodi_stubs, monkeypatch):
    meta = {'id': 'tt1', 'name': 'Channel', 'behaviorHints': {'isLive': True}}
    info, ids = _play(kodi_stubs, monkeypatch, 'series', 'tt1:1:1', meta)
    assert ids is None and 'season' not in info


def test_malformed_series_metadata_does_not_block_playback(kodi_stubs, monkeypatch):
    meta = {'id': 'tmdb:1', 'imdb_id': 'tt1', 'name': 'Show', 'videos': 5}
    _info, ids = _play(kodi_stubs, monkeypatch, 'series', 'tmdb:1:1:1', meta)
    assert ids is None
