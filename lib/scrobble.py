# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Which movie or episode is playing, in the terms a scrobbler add-on such as
`script.trakt` understands (pure Python, no ``xbmc*`` imports).

`script.trakt` identifies a video outside the Kodi library from two things:
the season/episode of the playing item (``VideoPlayer.Season``/``Episode``)
and `TRAKT_IDS_PROPERTY`, a JSON object of ids that names the movie or, for
an episode, its SHOW. Without the numbers it files an episode as a movie of
the same name and year (issue #174).
"""
import re

#: Window(10000) property `script.trakt` reads when playback starts and
#: clears when it stops or ends
#: (https://github.com/trakt/script.trakt/wiki/Providing-id's-to-facilitate-scrobbling).
TRAKT_IDS_PROPERTY = 'script.trakt.ids'

#: A Stremio id Trakt can resolve, with the episode numbers when it has them:
#: ``tt0903747``, ``tmdb:1396``, ``tt0903747:5:14``, ``tmdb:1396:5:14``.
_ID_RE = re.compile(r'(?:(tt[0-9]{1,12})|tmdb:([0-9]{1,12}))(?::([0-9]{1,5}):([0-9]{1,5}))?')

_MAX_NUMBER = 99999

#: Anime databases that number episodes per entry, not per season: such an
#: episode never maps onto the IMDb id of its show.
NATIVE_PREFIXES = ('kitsu:', 'mal:', 'anilist:', 'anidb:')


def _parse_id(value):
    """`(ids, season, episode)` of a Stremio id, or None when Trakt could
    not resolve it (``kitsu:1:5``, an add-on's own prefix)."""
    match = _ID_RE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    imdb, tmdb, season, episode = match.groups()
    ids = {'imdb': imdb} if imdb else {'tmdb': int(tmdb)}
    if season is None:
        return ids, None, None
    return ids, int(season), int(episode)


def _number(value):
    """A season/episode number from add-on JSON (some send strings), or None."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if 0 <= number <= _MAX_NUMBER else None


def video_entry(meta, video_id):
    """The entry of `meta`'s episode list that is `video_id`, or `{}`."""
    videos = meta.get('videos') if isinstance(meta, dict) else None
    for video in videos if isinstance(videos, list) else ():
        if isinstance(video, dict) and video.get('id') == video_id:
            return video
    return {}


def identify(stype, video_id, alias, meta):
    """`(ids, season, episode)` of the movie or episode being played.

    `video_id` is its Stremio id and `alias` the IMDb form of that id when
    the title is keyed by something else (`streamswindow.stream_alias`), or
    ``''``. `ids` is `{}` when nothing reliable is known, and the numbers are
    None for a movie or an unknown episode.

    Ids are only returned next to the numbering they belong to. A Kitsu entry
    numbers its episodes per entry, not per season, so its IMDb id with those
    numbers would scrobble another episode; and a show's id without numbers
    would be read as a movie's.
    """
    parsed = _parse_id(alias) or _parse_id(video_id)
    if stype == 'movie':
        return (parsed[0] if parsed and parsed[1] is None else {}), None, None
    if stype != 'series':
        return {}, None, None
    if parsed and parsed[1] is not None:
        return parsed
    video = video_entry(meta, video_id)
    season, episode = _number(video.get('season')), _number(video.get('episode'))
    if season is None or episode is None:
        return {}, None, None
    if video_id.startswith(NATIVE_PREFIXES):
        return {}, season, episode
    show = _parse_id(meta.get('id'))
    return (show[0] if show and show[1] is None else {}), season, episode
