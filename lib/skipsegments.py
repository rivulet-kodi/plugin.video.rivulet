# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Intro / recap / credits segments from two read-only crowd-sourced
providers, normalised and validated (pure Python, no ``xbmc*`` imports and
no network: the fetchers live in :mod:`lib.stremio.skipproviders`).

Providers (both open, no key, ODbL data; Rivulet never submits):

* **SkipDB** (``api.skipdb.tv``): matched against the release's duration,
  which it may shift the times for. Each segment carries a ``match``:
  ``exact``/``shifted`` are trustworthy, ``agnostic`` is a guess made
  without a duration, ``out-of-range`` is unusable.
* **IntroDB** (``api.introdb.app``): no release matching, mostly a single
  submission per segment and observed with garbage (a movie "intro" at
  2 h 05), so nothing from it is believed without :func:`validate`.

The merge is deliberately conservative and fails closed: a segment is
shown or skipped only when it passes every sanity rule, and two providers
that disagree about the same segment never average out into a third
opinion. A wrong skip costs the viewer a scene; a missing one costs
nothing they did not have before.
"""
import math
import re
from collections import namedtuple

INTRO = 'intro'
RECAP = 'recap'
OUTRO = 'outro'
POST_CREDITS = 'post_credits'

#: Segment kinds the player acts on, in the order they are reported.
KINDS = (INTRO, RECAP, OUTRO, POST_CREDITS)

SOURCE_SKIPDB = 'skipdb'
SOURCE_INTRODB = 'introdb'

#: A SkipDB segment whose release matched (`exact`), or was shifted onto it
#: (`shifted`), against the duration Kodi reported.
QUALITY_EXACT = 'exact'
QUALITY_SHIFTED = 'shifted'
#: SkipDB's answer when it was asked without a duration.
QUALITY_AGNOSTIC = 'agnostic'
#: Every IntroDB segment: one anonymous submission with no release match.
QUALITY_UNVERIFIED = 'unverified'

#: What a segment is worth: against another provider's disagreeing one, and
#: whether its start may mark an episode watched (`trusted_outro_start_ms`).
TRUSTED_QUALITIES = frozenset((QUALITY_EXACT, QUALITY_SHIFTED))

#: One validated segment. Times are milliseconds from the start of the file.
Segment = namedtuple('Segment', 'kind start_ms end_ms source quality')

MIN_SEGMENT_MS = 5000
MAX_INTRO_MS = 5 * 60 * 1000
MAX_RECAP_MS = 5 * 60 * 1000
MAX_OUTRO_MS = 15 * 60 * 1000
MAX_POST_CREDITS_MS = 15 * 60 * 1000

#: A segment may overshoot the duration Kodi reports by this much (the
#: container's duration and the release the times were submitted on differ
#: by a few seconds of padding at most).
DURATION_TOLERANCE_MS = 5000

#: An intro/recap that starts after this share of the runtime is not one.
LATE_INTRO_RATIO = 0.4
#: With no known duration the 40 % rule cannot run; an intro/recap starting
#: later than this into the file is refused instead (a movie "intro" at
#: 2 h 05 was seen in IntroDB's data).
MAX_UNKNOWN_INTRO_START_MS = 30 * 60 * 1000

#: An outro that starts before this share of the runtime is not credits.
EARLY_OUTRO_RATIO = 0.6

#: Two providers' copies of one segment agree when both edges are this
#: close; beyond it SkipDB decides (when its match is trusted), else neither.
AGREEMENT_MS = 10000

#: A provider's number is no larger than this (a day); anything beyond is
#: garbage and is refused before arithmetic can overflow or misbehave.
_MAX_MS = 24 * 60 * 60 * 1000

_IMDB_RE = re.compile(r'^tt[0-9]{7,9}$')
#: Season/episode bounds for a lookup identity; real shows stay far below.
_MAX_NUMBER = 100000


def _ms(value):
    """`value` as whole milliseconds, or None for anything that is not a
    finite number in ``[0, _MAX_MS]`` (booleans included: JSON ``true``
    is not a time)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        if not math.isfinite(value) or value < 0 or value > _MAX_MS:
            return None
        return int(value)
    except (OverflowError, ValueError):
        return None


def _span(start, end):
    start, end = _ms(start), _ms(end)
    if start is None or end is None:
        return None
    return start, end


def parse_skipdb(payload, duration_known):
    """`{kind: Segment}` from a SkipDB ``/api/segments`` body. Never raises.

    ``match`` decides what is kept: ``exact`` and ``shifted`` always,
    ``agnostic`` only when the lookup had no duration to match against
    (`duration_known` False) and so could not have said better,
    ``out-of-range`` and anything unrecognised never. ``preview`` is not a
    skippable kind. A ``0..0`` span is SkipDB's "no segment" marker, not
    data."""
    found = {}
    segments = payload.get('segments') if isinstance(payload, dict) else None
    if not isinstance(segments, dict):
        return found
    for kind in (INTRO, RECAP, OUTRO):
        entry = segments.get(kind)
        if not isinstance(entry, dict):
            continue
        match = entry.get('match')
        if match in (QUALITY_EXACT, QUALITY_SHIFTED):
            quality = match
        elif match == QUALITY_AGNOSTIC and not duration_known:
            quality = QUALITY_AGNOSTIC
        else:
            continue
        span = _span(entry.get('start_ms'), entry.get('end_ms'))
        if span is None or span == (0, 0):
            continue
        found[kind] = Segment(kind, span[0], span[1], SOURCE_SKIPDB, quality)
    return found


def _introdb_span(entry):
    """`(start_ms, end_ms)` of one IntroDB entry: the ``*_ms`` pair when
    both are usable, else the ``*_sec`` pair; None when neither is."""
    span = _span(entry.get('start_ms'), entry.get('end_ms'))
    if span is not None:
        return span
    start, end = entry.get('start_sec'), entry.get('end_sec')
    if (isinstance(start, bool) or isinstance(end, bool)
            or not isinstance(start, (int, float)) or not isinstance(end, (int, float))):
        return None
    try:
        return _span(start * 1000, end * 1000)
    except OverflowError:
        return None


def parse_introdb(payload):
    """`{kind: Segment}` from an IntroDB ``/segments`` body. Never raises.

    A ``no_<kind>`` flag set to ``true`` means the community found nothing
    to skip, so that kind is dropped even when a stale span came with it.
    ``post_credits`` is read like the others; whether it applies (a movie
    with a valid outro) is :func:`merge_segments`' call."""
    found = {}
    if not isinstance(payload, dict):
        return found
    for kind in KINDS:
        entry = payload.get(kind)
        if not isinstance(entry, dict) or payload.get('no_' + kind) is True:
            continue
        span = _introdb_span(entry)
        if span is None or span == (0, 0):
            continue
        found[kind] = Segment(kind, span[0], span[1], SOURCE_INTRODB, QUALITY_UNVERIFIED)
    return found


_MAX_LENGTH_MS = {INTRO: MAX_INTRO_MS, RECAP: MAX_RECAP_MS, OUTRO: MAX_OUTRO_MS,
                  POST_CREDITS: MAX_POST_CREDITS_MS}


def validate(segment, duration_ms):
    """Whether `segment` passes every sanity rule.

    Always: ``end > start``, at least :data:`MIN_SEGMENT_MS` long, no longer
    than its kind allows (intro/recap 5 min, outro 15 min). With a known
    duration: it may not end past ``duration + DURATION_TOLERANCE_MS``, an
    intro/recap may not start after 40 % of the runtime, and an outro (or
    post-credits scene) may not start before 60 %. Without a duration the
    last two cannot be judged, so an outro or post-credits scene is refused
    outright (fail closed); an intro/recap must then start within the first
    :data:`MAX_UNKNOWN_INTRO_START_MS`."""
    start, end = segment.start_ms, segment.end_ms
    if end <= start or end - start < MIN_SEGMENT_MS:
        return False
    if end - start > _MAX_LENGTH_MS.get(segment.kind, 0):
        return False
    known = duration_ms is not None and duration_ms > 0
    if segment.kind in (OUTRO, POST_CREDITS):
        return known and end <= duration_ms + DURATION_TOLERANCE_MS \
            and start >= duration_ms * EARLY_OUTRO_RATIO
    if known:
        return end <= duration_ms + DURATION_TOLERANCE_MS and start <= duration_ms * LATE_INTRO_RATIO
    return start <= MAX_UNKNOWN_INTRO_START_MS


def _agree(first, second):
    return (abs(first.start_ms - second.start_ms) <= AGREEMENT_MS
            and abs(first.end_ms - second.end_ms) <= AGREEMENT_MS)


def _pick(skipdb, introdb):
    """One kind's winner among the two providers' validated segments."""
    if skipdb is None:
        return introdb
    if introdb is None or _agree(skipdb, introdb):
        return skipdb
    # They disagree: only a release-matched SkipDB answer is a reason to
    # prefer one over the other; otherwise nobody is believed.
    return skipdb if skipdb.quality in TRUSTED_QUALITIES else None


def _drop_reason(segment, duration_ms):
    """Why `validate` refused `segment` (for the log; never decides anything)."""
    if duration_ms and duration_ms > 0 and segment.end_ms > duration_ms + DURATION_TOLERANCE_MS:
        return 'out of range'
    return 'invalid'


def merge_segments(skipdb, introdb, duration_ms, movie=False, dropped=None):
    """The validated `{kind: Segment}` of both providers' parsed answers
    (:func:`parse_skipdb`, :func:`parse_introdb`). Never raises.

    Each provider's segments are validated first, so an invalid SkipDB one
    counts as missing and IntroDB may fill the kind. Per kind: SkipDB wins
    when both have it and agree (or when it is release-matched and they
    do not); IntroDB stands alone when SkipDB has nothing; a disagreement
    with an unmatched SkipDB answer drops the kind. `post_credits` is only
    ever a movie's and only with a valid outro it starts inside or after;
    the outro is cut to end where the scene begins, so skipping the
    credits never skips the scene.

    `dropped`, when a list, receives one ``'<kind> <source> (<reason>)'``
    string per provider segment that did not make it (for the log only)."""
    try:
        merged = {}
        for kind in KINDS:
            first = skipdb.get(kind) if isinstance(skipdb, dict) else None
            second = introdb.get(kind) if isinstance(introdb, dict) else None
            for candidate in (first, second):
                if candidate is not None and not validate(candidate, duration_ms) and dropped is not None:
                    dropped.append('%s %s (%s)' % (kind, candidate.source, _drop_reason(candidate, duration_ms)))
            first = first if first is not None and validate(first, duration_ms) else None
            second = second if second is not None and validate(second, duration_ms) else None
            picked = _pick(first, second)
            if picked is not None:
                merged[kind] = picked
            if dropped is not None and first is not None and second is not None and picked is not second:
                if picked is first:
                    dropped.append('%s %s (disagrees with %s)' % (kind, second.source, first.source))
                else:
                    dropped.append('%s %s and %s (disagree, %s unmatched)' % (kind, first.source, second.source, first.source))
        return _settle_post_credits(merged, movie)
    except Exception:  # noqa: BLE001 - arbitrary provider payloads must degrade to "no segments", never raise
        return {}


def _settle_post_credits(merged, movie):
    post = merged.pop(POST_CREDITS, None)
    outro = merged.get(OUTRO)
    if post is None or outro is None or not movie:
        return merged
    if post.start_ms <= outro.start_ms:
        return merged
    if post.start_ms < outro.end_ms:
        if post.start_ms - outro.start_ms < MIN_SEGMENT_MS:
            del merged[OUTRO]
            return merged
        merged[OUTRO] = outro._replace(end_ms=post.start_ms)
    merged[POST_CREDITS] = post
    return merged


def describe(segments):
    """`segments` as one log line fragment: ``intro 2.0-92.0 skipdb/exact,
    outro 3195.7-3220.2 introdb/unverified; recap none`` (seconds)."""
    kept = ['%s %.1f-%.1f %s/%s' % (segment.kind, segment.start_ms / 1000.0, segment.end_ms / 1000.0,
                                     segment.source, segment.quality)
            for segment in (segments.get(kind) for kind in KINDS) if segment is not None]
    missing = [kind for kind in (INTRO, RECAP, OUTRO) if kind not in segments]
    absent = ', '.join('%s none' % kind for kind in missing)
    return '; '.join(part for part in (', '.join(kept), absent) if part)


def outro_start_ms(segments):
    """Start of the credits in `segments`, or None when none is known."""
    outro = segments.get(OUTRO) if segments else None
    return outro.start_ms if outro is not None else None


def trusted_outro_start_ms(segments):
    """:func:`outro_start_ms`, but only for an outro worth marking an
    episode watched on: SkipDB's release-matched answer (exact/shifted). An
    IntroDB (or unmatched SkipDB) outro still drives the button and the
    countdown, never the watched mark: one anonymous submission is too weak
    to finish an episode on."""
    outro = segments.get(OUTRO) if segments else None
    if outro is None or outro.quality not in TRUSTED_QUALITIES:
        return None
    return outro.start_ms


def identity_from_context(context):
    """`(imdb_id, season, episode)` for the playback `context` describes
    (`season`/`episode` None for a movie), or None when it cannot be looked
    up: a live channel, a non-IMDb id, an episode id that does not carry
    ``<id>:<season>:<episode>``.

    The series id is the show's own (`context['id']`); the episode comes
    from `video_id`, the Stremio form ``tt0903747:5:14``."""
    if not isinstance(context, dict) or context.get('live'):
        return None
    imdb = str(context.get('id') or '').split(':', 1)[0]
    if not _IMDB_RE.match(imdb):
        return None
    ctype = context.get('type')
    if ctype == 'movie':
        return imdb, None, None
    if ctype != 'series':
        return None
    parts = str(context.get('video_id') or '').split(':')
    if len(parts) < 3 or parts[0] != imdb:
        return None
    try:
        season, episode = int(parts[-2]), int(parts[-1])
    except ValueError:
        return None
    if not 0 <= season <= _MAX_NUMBER or not 1 <= episode <= _MAX_NUMBER:
        return None
    return imdb, season, episode
