"""Property tests for the pure parsers that read data a third party wrote:
the packed watched bitmap, the lz-string payload codec, addon transport
URLs, release/update timestamps, manifest versions, IMDb ids, the JSON
nesting guard and the adult-content markers.

Each property states what a caller relies on (a bounded decode, a round
trip, a URL that stays one path, a loopback spelling never judged public),
not that a function merely returns.
"""
import base64
import datetime
import ipaddress
import json
import re
import zlib
from urllib.parse import urlsplit

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from lib import library
from lib.stremio import (
    addoncatalogs,
    addons,
    contentrating,
    jsonfile,
    lastvideos,
    lzstring,
    ratings,
    server,
)
from lib.stremio import watchedbitfield as wb
from lib.ui import binge
from tests.fuzz_strategies import any_text, json_values

# --- watched bitfield ---------------------------------------------------------

_video_ids = st.lists(
    st.one_of(
        st.text(max_size=8),
        st.builds('tt{:07d}:{}:{}'.format, st.integers(0, 9999999), st.integers(0, 40), st.integers(0, 40)),
    ),
    unique=True, max_size=40,
)


def _packed(raw):
    return base64.b64encode(zlib.compress(raw)).decode('ascii')


_serialized = st.one_of(
    any_text,
    st.builds(
        '{}:{}:{}'.format, st.text(max_size=6), st.one_of(st.integers(-5, 10**12), any_text),
        st.one_of(any_text, st.binary(max_size=40).map(lambda raw: _packed(raw))),
    ),
)


@given(_serialized, _video_ids)
@example('a:1:' + _packed(b'\x01'), ['a'])
@example('a:%d:' % 10**9, ['a'])
@example('a:100000000000000000000:eJzjAgAACwAL', ['a'])
@example('a:2:eJzjAgAACwAL', [])
@example('a:1:\u00e9\u00e9\u00e9\u00e9', ['a'])
@example('a:0:eJzjAgAACwAL', ['a'])
def test_decode_is_bounded_and_fails_only_with_bitfield_error(serialized, video_ids):
    try:
        field = wb.WatchedBitfield.construct_and_resize(serialized, video_ids)
    except wb.BitFieldError:
        return
    # The anchor length is capped, so the decoded bitmap cannot outgrow the
    # list plus the allowed slack (a few kB of bytes, never gigabytes).
    assert len(field.bitfield.values) <= (wb._MAX_ANCHOR_SLACK + len(video_ids)) // 8 + 1 + 8 * 1024
    assert field.video_ids == list(video_ids)
    marked = wb.watched_video_ids(serialized, video_ids)
    assert marked is None or marked <= set(video_ids)
    if field.anchor_not_found:
        assert marked is None
        assert wb.set_all_watched(serialized, video_ids) is None


@given(_video_ids.filter(bool), st.data())
def test_serialize_decode_round_trip_keeps_every_mark(video_ids, data):
    flags = data.draw(st.lists(st.booleans(), min_size=len(video_ids), max_size=len(video_ids)))
    field = wb.WatchedBitfield.construct_from_array(flags, video_ids)
    text = field.serialize()
    assert wb.watched_video_ids(text, video_ids) == {vid for vid, flag in zip(video_ids, flags) if flag}
    # The anchor is the last watched slot (or the first when nothing is), so
    # episodes an addon appends later do not move the marks.
    appended = video_ids + ['new-1', 'new-2']
    assert wb.watched_video_ids(text, appended) == {vid for vid, flag in zip(video_ids, flags) if flag}


@given(_video_ids.filter(bool), st.data())
def test_set_all_watched_marks_exactly_the_requested_ids(video_ids, data):
    flags = data.draw(st.lists(st.booleans(), min_size=len(video_ids), max_size=len(video_ids)))
    start = wb.WatchedBitfield.construct_from_array(flags, video_ids).serialize()
    on = wb.set_all_watched(start, video_ids, True)
    assert wb.watched_video_ids(on, video_ids) == set(video_ids)
    off = wb.set_all_watched(on, video_ids, False)
    assert wb.watched_video_ids(off, video_ids) == set()
    one = data.draw(st.sampled_from(video_ids))
    single = wb.set_video_watched(off, video_ids, one, True)
    assert single is not None
    assert wb.watched_video_ids(single, video_ids) == {one}
    assert wb.set_video_watched(off, video_ids, one + '\x00absent', True) is None


@given(st.lists(st.fixed_dictionaries({}, optional={
    'id': st.one_of(st.none(), st.text(max_size=5), st.integers()),
    'season': st.one_of(st.none(), st.integers(-3, 5), st.booleans(), st.text(max_size=3)),
    'episode': st.one_of(st.none(), st.integers(-3, 5), st.booleans(), st.floats(allow_nan=True)),
    'released': st.one_of(st.none(), st.integers(), st.text(max_size=12)),
}) | json_values, max_size=12))
def test_sorted_video_ids_is_a_permutation_in_key_order_and_is_order_independent(videos):
    ids = wb.sorted_video_ids(videos)
    usable = [v['id'] for v in videos if isinstance(v, dict) and v.get('id')]
    assert sorted(map(repr, ids)) == sorted(map(repr, usable))
    keys = [wb.video_sort_key(v) for v in sorted(
        (v for v in videos if isinstance(v, dict) and v.get('id')), key=wb.video_sort_key)]
    assert keys == sorted(keys)


# --- lz-string ----------------------------------------------------------------


#: A high surrogate directly followed by a low one *is* one astral character
#: in UTF-16, the unit the format is defined on; it decodes as that character.
_PAIR = re.compile('[\ud800-\udbff][\udc00-\udfff]')
_any_unicode = st.text(alphabet=st.characters(exclude_categories=()), max_size=200).filter(
    lambda text: not _PAIR.search(text))


@given(_any_unicode)
@example('\ud800')
@example('\udc00\ud800')
@example('\U0001F600')
@example('a\U00010000\uffff\U0010ffff')
@example('\x00\xff\u0100\uffff')
@example('a' * 500)
def test_lzstring_round_trips_any_text_and_stays_uri_safe(text):
    packed = lzstring.compress_to_encoded_uri_component(text)
    assert re.fullmatch(r'[A-Za-z0-9+\-$]+', packed)
    assert lzstring.decompress_from_encoded_uri_component(packed) == text


@given(st.text(alphabet=lzstring._URI_SAFE_ALPHABET + ' =%/\u00e9', max_size=60))
def test_lzstring_decode_of_garbage_is_none_or_text(data):
    out = lzstring.decompress_from_encoded_uri_component(data)
    assert out is None or isinstance(out, str)


@given(_any_unicode.filter(bool))
def test_lzstring_decode_treats_space_as_plus(text):
    packed = lzstring.compress_to_encoded_uri_component(text)
    assert lzstring.decompress_from_encoded_uri_component(packed.replace('+', ' ')) == text


@given(st.text(alphabet=lzstring._URI_SAFE_ALPHABET, min_size=1, max_size=40), st.integers(1, 6))
def test_lzstring_truncated_payload_never_raises(text, cut):
    packed = lzstring.compress_to_encoded_uri_component(text)
    out = lzstring.decompress_from_encoded_uri_component(packed[:-cut] or packed)
    assert out is None or isinstance(out, str)


# --- transport URLs -----------------------------------------------------------

_url_text = st.one_of(
    any_text,
    st.builds(
        '{}://{}{}{}{}{}'.format,
        st.sampled_from(['http', 'https', 'HTTP', 'ftp', 'file', 'javascript', '', 'stremio']),
        st.sampled_from(['', 'u:p@', '@']),
        st.sampled_from(['addon.example', 'localhost', '127.0.0.1', '[::1]', '8.8.8.8', '', '[', 'a b', '0x7f.1']),
        st.sampled_from(['', ':7000', ':99999', ':x', ':']),
        st.sampled_from(['', '/', '/manifest.json', '/a%2Fb/manifest.json', '/\x00']),
        st.sampled_from(['', '?x=1', '?', '#f', '?a=b#c']),
    ),
)


@given(_url_text)
@example('http://[::ffff:8.8.8.8]/manifest.json')
@example('https://u:p@addon.example/manifest.json')
@example('https://addon.example/manifest.json#x')
@example('https://addon.example:99999/manifest.json')
def test_validate_transport_url_accepts_only_clean_http_urls_and_is_idempotent(url):
    try:
        clean = addons.validate_transport_url(url)
    except addons.AddonError as exc:
        assert url not in str(exc) or len(url) < 4  # the message never repeats the URL
        return
    parts = urlsplit(clean)
    assert parts.scheme in ('http', 'https')
    assert parts.hostname and not parts.fragment and parts.username is None and parts.password is None
    assert parts.netloc == parts.netloc.lower()
    assert addons.validate_transport_url(clean) == clean
    if parts.scheme == 'http':
        assert addons._is_local_host(parts.hostname)


def _spellings(addr):
    """Every legacy spelling of an IPv4 address the resolver also accepts."""
    number = int(addr)
    octets = addr.packed
    yield str(addr)
    yield str(number)
    yield hex(number)
    yield '.'.join(str(o) for o in octets)
    yield '.'.join('0x%x' % o for o in octets)
    yield '.'.join('0%o' % o for o in octets)
    yield '::ffff:%s' % addr
    yield '[::ffff:%s]' % addr


@given(st.integers(0, 2**24 - 1).map(lambda n: ipaddress.IPv4Address(0x7F000000 | n)), st.integers(0, 7))
def test_every_spelling_of_a_loopback_address_is_local(addr, which):
    spelling = list(_spellings(addr))[which]
    host = spelling if spelling.startswith('[') else ('[%s]' % spelling if ':' in spelling else spelling)
    assert addons.validate_transport_url('http://%s:7000/manifest.json' % host).startswith('http://')
    assert addons._is_local_host(spelling.strip('[]'))


@given(st.ip_addresses(v=4), st.integers(0, 7))
def test_a_public_ipv4_is_never_local_in_any_spelling(addr, which):
    if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_reserved \
            or addr.is_multicast or addr in ipaddress.ip_network('100.64.0.0/10'):
        return
    spelling = list(_spellings(addr))[which].strip('[]')
    assert not addons._is_local_host(spelling)
    host = '[%s]' % spelling if ':' in spelling else spelling
    with pytest.raises(addons.AddonError):
        addons.validate_transport_url('http://%s/manifest.json' % host)


@given(st.sampled_from(['https://addon.example', 'https://addon.example:8443/sub', 'http://localhost:7000']),
       st.sampled_from(['', '?a=b', '?token=x%2Fy&z=1']), st.text(max_size=12), st.text(max_size=12), st.text(max_size=12))
def test_a_built_resource_url_still_validates_and_keeps_host_and_query(base, query, resource, rtype, rid):
    built = addons.build_resource_url(base + '/manifest.json' + query, resource, rtype, rid)
    clean = addons.validate_transport_url(built)
    assert urlsplit(clean).netloc == urlsplit(base).netloc
    assert urlsplit(clean).query == query[1:]
    assert urlsplit(clean).path.endswith('.json')


# --- timestamps ---------------------------------------------------------------

_moments = st.datetimes(min_value=datetime.datetime(1971, 1, 2), max_value=datetime.datetime(2099, 12, 30)).map(
    lambda moment: moment.replace(microsecond=0))
_offsets = st.integers(-14 * 60, 14 * 60)


def _render(moment, minutes, style, fraction):
    """`moment` (UTC wall clock) written as a local time `minutes` east of UTC."""
    local = moment + datetime.timedelta(minutes=minutes)
    text = local.strftime('%Y-%m-%dT%H:%M:%S') + ('.%03d' % fraction if fraction is not None else '')
    if style == 'Z' and minutes == 0:
        return text + 'Z'
    sign = '+' if minutes >= 0 else '-'
    hh, mm = divmod(abs(minutes), 60)
    return text + '%s%02d%s%02d' % (sign, hh, ':' if style != 'compact' else '', mm)


@given(_moments, _offsets, st.sampled_from(['Z', 'colon', 'compact']), st.none() | st.integers(0, 999))
def test_every_timestamp_reader_agrees_on_the_utc_instant(moment, minutes, style, fraction):
    text = _render(moment, minutes, style, fraction)
    want = moment.replace(tzinfo=datetime.timezone.utc)
    assert binge._released_at(text) == want
    assert lastvideos._utc_stamp(text) == want.strftime('%Y-%m-%dT%H:%M:%SZ')
    assert library._normalize_iso(text) == want.strftime('%Y-%m-%dT%H:%M:%SZ')


@given(st.dates(min_value=datetime.date(1971, 1, 2), max_value=datetime.date(2099, 12, 30)))
def test_a_date_alone_is_midnight_utc_and_not_yet_released_before_it(day):
    moment = binge._released_at(day.isoformat())
    assert moment == datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc)
    before = moment - datetime.timedelta(seconds=1)
    assert binge._released({'released': day.isoformat()}, now=before) is False
    assert binge._released({'released': day.isoformat()}, now=moment) is True


@given(json_values)
@example('9999-99-99T99:99:99+99:99')
@example('0000-01-01T00:00:00+14:00')
@example('0001-01-01T00:00:00+05:00')
@example('9999-12-31T23:59:59-23:59')
@example('2026-02-30')
@example('\u0662\u0660\u0662\u0666-01-01')
@example('2026-01-01T00:00:00+\u0660\u0661:00')
@example('2026-01-01T00:00:00+9999')
def test_timestamp_readers_return_a_value_or_none_on_any_input(value):
    moment = binge._released_at(value)
    assert moment is None or (moment.tzinfo is not None and moment.utcoffset() == datetime.timedelta(0))
    assert isinstance(binge._released({'released': value}), bool)
    stamp = lastvideos._utc_stamp(value)
    assert stamp is None or (isinstance(stamp, str) and stamp.endswith('Z') and len(stamp) == 20)
    normal = library._normalize_iso(value)
    assert normal is None or re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', normal)


@given(_moments, _offsets)
def test_utc_stamps_sort_as_text_in_time_order(moment, minutes):
    other = moment + datetime.timedelta(seconds=1)
    first = lastvideos._utc_stamp(_render(moment, minutes, 'colon', None))
    second = lastvideos._utc_stamp(_render(other, 0, 'Z', None))
    assert first < second


# --- versions and ids ---------------------------------------------------------

_dotted = st.lists(st.integers(0, 10**6), min_size=1, max_size=5).map(lambda parts: '.'.join(map(str, parts)))


@given(json_values, json_values)
@example('1.' + '9' * 5000, '1.0')
@example('\u0663.1', '1.1')
def test_is_newer_never_raises_and_is_never_symmetric(left, right):
    assert not (addoncatalogs._is_newer(left, right) and addoncatalogs._is_newer(right, left))
    assert not addoncatalogs._is_newer(left, left)


@given(_dotted, _dotted, _dotted)
def test_is_newer_orders_dotted_numbers_transitively_and_numerically(a, b, c):
    def number(text):
        return tuple(int(part) for part in text.split('.'))
    if len(number(a)) == len(number(b)):
        assert addoncatalogs._is_newer(a, b) == (number(a) > number(b))
    if addoncatalogs._is_newer(a, b) and addoncatalogs._is_newer(b, c):
        assert addoncatalogs._is_newer(a, c)


_imdb_text = st.one_of(
    any_text,
    st.builds('{}tt{}{}'.format, st.sampled_from(['', 'x', ' ', 'tmdb:']), st.text('0123456789\u0663\u0664', max_size=10),
              st.sampled_from(['', ':1:2', 'x', ':'])),
)


@given(st.one_of(_imdb_text, st.dictionaries(st.sampled_from(['id', 'imdb_id', 'imdbId', 'imdbID']), _imdb_text,
                                            max_size=3), json_values))
@example('tt\u0661\u0662\u0663\u0664\u0665\u0666\u0667')
@example({'id': 'tmdb:12', 'imdbId': 'tt0944947'})
@example('tt0944947:1:3')
def test_imdb_id_of_returns_only_an_ascii_id_that_occurs_in_the_input(value):
    found = ratings.imdb_id_of(value)
    assert found == '' or re.fullmatch(r'tt[0-9]{7,8}', found)
    assert ratings.imdb_id_of(found) == found
    if isinstance(value, str) and found:
        assert found in value


# --- server helpers -----------------------------------------------------------


@given(json_values)
@example('0/../../settings?')
@example(True)
@example(-2)
def test_clean_file_idx_is_always_an_int_the_engine_path_can_hold(value):
    cleaned = server._clean_file_idx(value)
    assert type(cleaned) is int and cleaned >= server.UNKNOWN_FILE_IDX
    if cleaned != server.UNKNOWN_FILE_IDX:
        assert cleaned == value


@given(any_text)
def test_ftp_filename_is_one_path_segment_or_none(url):
    name = server._ftp_filename(url)
    assert name is None or (name != '' and '/' not in name)


# --- JSON nesting guard -------------------------------------------------------

#: Far past the interpreter's recursion limit: must be refused by counting,
#: never parsed, on every supported Python (3.8 aborts the process instead
#: of raising `RecursionError`). Not run through Hypothesis, which lifts the
#: recursion limit around each example.
_HOSTILE = 100_000


def _nested(depth, openers, leaf):
    head = ''.join('[' if kind == 0 else '{"k":' for kind in openers[:depth])
    tail = ''.join(']' if kind == 0 else '}' for kind in reversed(openers[:depth]))
    return head + leaf + tail


_leaves = st.sampled_from(['0', '"x"', '"[[[{{{"', '"\\"]]]}"', 'null', '"\\\\"'])


@given(st.integers(0, jsonfile.MAX_DEPTH + 40), st.lists(st.integers(0, 1), min_size=jsonfile.MAX_DEPTH + 40,
                                                        max_size=jsonfile.MAX_DEPTH + 40), _leaves, st.booleans())
@settings(max_examples=40)
def test_nesting_guard_accepts_up_to_the_cap_and_rejects_past_it(depth, openers, leaf, as_bytes):
    # A leaf is not a container, so a document of `depth` openers nests `depth` levels.
    text = _nested(depth, openers, leaf)
    raw = text.encode() if as_bytes else text
    if depth <= jsonfile.MAX_DEPTH:
        assert jsonfile.loads(raw) == json.loads(text)
    else:
        with pytest.raises(ValueError):
            jsonfile.loads(raw)


@given(st.text(alphabet='[]{}":,\\ a0', max_size=60))
def test_loads_on_bracket_soup_is_json_or_value_error(text):
    try:
        expected = json.loads(text)
    except ValueError:
        with pytest.raises(ValueError):
            jsonfile.loads(text)
        return
    assert jsonfile.loads(text) == expected


@pytest.mark.parametrize('raw', [
    b'[' * _HOSTILE + b']' * _HOSTILE,
    b'{"k":' * _HOSTILE + b'0' + b'}' * _HOSTILE,
    ('[' * _HOSTILE).encode(),
    ('[' * _HOSTILE),
    b'[' * _HOSTILE + b'"' + b']' * _HOSTILE,
], ids=['arrays', 'objects', 'unclosed-bytes', 'unclosed-text', 'unterminated-string'])
def test_hostile_nesting_is_refused_without_recursing(raw):
    with pytest.raises(ValueError):
        jsonfile.loads(raw)


# --- adult markers ------------------------------------------------------------

_markers = sorted(contentrating._ADULT_MARKERS)
_adult_inputs = st.one_of(
    json_values,
    st.fixed_dictionaries({}, optional={
        'id': any_text | st.sampled_from(_markers), 'name': any_text, 'type': any_text | st.sampled_from(['xxx', 'XXX ']),
        'genres': st.lists(any_text, max_size=3) | any_text, 'genre': any_text, 'adult': json_values,
        'types': st.lists(any_text, max_size=3) | any_text, 'catalogs': st.lists(json_values, max_size=3),
        'behaviorHints': st.dictionaries(st.sampled_from(['adult', 'x']), json_values, max_size=2),
    }),
)


@given(_adult_inputs)
def test_adult_checks_return_a_bool_for_any_input(value):
    assert isinstance(contentrating.is_adult_meta(value), bool)
    assert isinstance(contentrating.is_adult_catalog(value, value), bool)
    assert isinstance(contentrating.is_adult_manifest(value), bool)


@given(st.sampled_from(_markers), st.sampled_from(['', ' ', '-', '_', '.', ':']), st.text('abcxyz ', max_size=6),
       st.sampled_from(['id', 'name']))
def test_a_marker_word_is_adult_but_one_glued_to_letters_is_not(marker, sep, filler, field):
    assert contentrating.is_adult_meta({field: (filler.strip() + sep + marker).strip(' ') if sep else marker})
    assert contentrating.is_adult_meta({field: marker.upper()})
    assert not contentrating.is_adult_meta({field: 'q' + marker + 'q'})


@given(_adult_inputs.filter(lambda v: isinstance(v, dict)), st.booleans())
def test_an_explicit_adult_flag_overrules_every_other_signal(meta, flag):
    assert contentrating.is_adult_meta(dict(meta, adult=flag)) is flag
    assert contentrating.is_adult_manifest(dict(meta, behaviorHints={'adult': flag})) is flag
