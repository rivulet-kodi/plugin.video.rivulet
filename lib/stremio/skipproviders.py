# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Network side of skip segments: one lookup per playback against SkipDB
and IntroDB, answered as the merged, validated segments of
:mod:`lib.skipsegments` (pure Python, no ``xbmc*`` imports).

Both services are open and read-only here (no key, no submission). Their
data is ODbL: attribution lives in the settings page, and nothing is
bulk-downloaded or kept on disk. The only memory is a small in-process
cache so one episode is asked for once per Kodi session, however many
times it starts.

A lookup never raises and never takes longer than `timeout` per request:
the caller runs it on a background thread while the video already plays,
and a provider that is down, slow, hostile or malformed just yields no
segments. Requests go through `lib.stremio.addons.fetch_json`, which
brings the shared host policy (https only), the redirect check and the
response-size cap every other network read of this add-on has.
"""
import threading
from collections import OrderedDict
from urllib.parse import urlencode

from lib import skipsegments
from lib.stremio import addons
from lib.stremio.fanout import map_bounded

SKIPDB_URL = 'https://api.skipdb.tv/api/segments'
INTRODB_URL = 'https://api.introdb.app/segments'

TIMEOUT_SECONDS = 5

#: Both providers are asked at once.
_MAX_WORKERS = 2

#: Episodes remembered per process; a binge session touches a handful.
_CACHE_LIMIT = 16

_cache = OrderedDict()  # type: OrderedDict[tuple, Segments]
_cache_lock = threading.Lock()


class Segments(dict):
    """`{kind: Segment}` plus `report`, a log-ready account of the lookup:
    how each provider answered and which of their segments were dropped."""

    report = ''


def skipdb_url(imdb_id, season, episode, duration_s):
    """SkipDB's request URL. A positive `duration_s` lets it match or shift
    the times to this release (`adjust=conservative` keeps it from
    stretching them when unsure); a movie has no season/episode."""
    query = [('imdb_id', imdb_id)]
    if season is not None and episode is not None:
        query += [('season', season), ('episode', episode)]
    if duration_s > 0:
        query += [('duration', duration_s), ('adjust', 'conservative')]
    return '%s?%s' % (SKIPDB_URL, urlencode(query))


def introdb_url(imdb_id, season, episode):
    """IntroDB's request URL (no release matching: no duration is sent)."""
    if season is not None and episode is not None:
        query = [('imdb_id', imdb_id), ('season', season), ('episode', episode)]
    else:
        query = [('imdb_id', imdb_id), ('is_movie', 'true')]
    return '%s?%s' % (INTRODB_URL, urlencode(query))


def _new_session():
    requests = addons._ensure_requests()
    if requests is None:
        return None
    session = requests.Session()
    session.headers['User-Agent'] = addons.USER_AGENT
    return session


def _fetch(url, parse, session_factory):
    """`(parse(payload), status)` of `url`: `status` is 'ok', 'timeout' or
    'failed' and the parsed value None when the provider could not be read
    (every failure; the reason is only ever logged, never acted on)."""
    session = None
    try:
        session = (session_factory or _new_session)()
        if session is None:
            return None, 'failed'
        return parse(addons.fetch_json(session, TIMEOUT_SECONDS, url)), 'ok'
    except Exception as exc:  # noqa: BLE001 - a provider failure must never reach the player
        return None, 'timeout' if 'timeout' in addons.addon_error_detail(exc).lower() else 'failed'
    finally:
        close = getattr(session, 'close', None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass


def _copy(segments):
    copy = Segments(segments)
    copy.report = segments.report
    return copy


def lookup(imdb_id, season, episode, duration_s, session_factory=None):
    """The merged `{kind: Segment}` for one episode (``season``/``episode``
    None for a movie) of a file `duration_s` seconds long (0 when unknown);
    `{}` when nothing usable came back. Never raises.

    Only an answer both providers gave is remembered: a lookup that lost
    one to a timeout is not frozen into the cache as "nothing there"."""
    try:
        duration_s = int(duration_s) if duration_s and duration_s > 0 else 0
    except (TypeError, ValueError, OverflowError):
        duration_s = 0
    key = (imdb_id, season, episode, duration_s)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _copy(_cache[key])
    duration_known = duration_s > 0
    jobs = (
        (skipdb_url(imdb_id, season, episode, duration_s),
         lambda payload: skipsegments.parse_skipdb(payload, duration_known)),
        (introdb_url(imdb_id, season, episode), skipsegments.parse_introdb),
    )
    try:
        fetched = map_bounded(lambda job: _fetch(job[0], job[1], session_factory), jobs, _MAX_WORKERS)
        answers = [answer for answer, _status in fetched]
        dropped = []
        merged = Segments(skipsegments.merge_segments(
            answers[0], answers[1], duration_s * 1000, movie=season is None, dropped=dropped))
        merged.report = 'skipdb %s, introdb %s' % (fetched[0][1], fetched[1][1])
        if dropped:
            merged.report += '; dropped: ' + ', '.join(dropped)
    except Exception:  # noqa: BLE001 - never raise into the player
        return Segments()
    if all(answer is not None for answer in answers):
        with _cache_lock:
            _cache[key] = merged
            while len(_cache) > _CACHE_LIMIT:
                _cache.popitem(last=False)
    return _copy(merged)
