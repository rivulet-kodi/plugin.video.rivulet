"""Property tests for the host/network policy (``lib.stremio.addons._is_local_host``,
used by the addon URL validator and logocheck) and for ``redact_url``.

The policy decides whether plaintext HTTP is allowed and whether a logo probe
may be steered at a host, so the properties are about *spellings*: the same
address written in every form the resolver accepts must get the same verdict.
"""
import ipaddress
from urllib.parse import urlsplit

from hypothesis import example, given
from hypothesis import strategies as st

from lib.stremio import addons, server
from lib.ui import logocheck

_ipv4 = st.integers(0, 2 ** 32 - 1).map(ipaddress.IPv4Address)
_ipv6 = st.integers(0, 2 ** 128 - 1).map(ipaddress.IPv6Address)


def _is_local_ip(addr):
    return addr.is_loopback or addr.is_private or addr.is_link_local


def _spellings_v4(addr):
    """Every legacy spelling of an IPv4 address that inet_aton accepts."""
    a, b, c, d = addr.packed
    value = int(addr)
    return [
        str(addr),
        str(value),
        hex(value),
        '0x%02x.0x%02x.0x%02x.0x%02x' % (a, b, c, d),
        '0%o.0%o.0%o.0%o' % (a, b, c, d),
        '%d.%d.%d' % (a, b, (c << 8) | d),
        '%d.%d' % (a, value & 0xFFFFFF),
        str(addr) + '.',
    ]


_local_v4 = _ipv4.filter(lambda a: _is_local_ip(a))
_public_v4 = _ipv4.filter(lambda a: a.is_global)
_public_v6 = _ipv6.filter(lambda a: a.is_global and a.ipv4_mapped is None)


@given(_local_v4)
def test_every_spelling_of_a_local_ipv4_is_local(addr):
    for spelling in _spellings_v4(addr):
        assert addons._is_local_host(spelling), spelling
    assert addons._is_local_host('::ffff:%s' % addr)
    assert addons._is_local_host('::ffff:%02x%02x:%02x%02x' % tuple(addr.packed))


@example(ipaddress.IPv4Address('8.8.8.8'))
@given(_public_v4)
def test_public_ipv4_is_not_local_in_any_spelling(addr):
    for spelling in _spellings_v4(addr):
        assert not addons._is_local_host(spelling), spelling
    assert not addons._is_local_host('::ffff:%s' % addr)


@given(_ipv6)
def test_ipv6_verdict_follows_the_embedded_address(addr):
    for text in (str(addr), addr.exploded):
        if addr.ipv4_mapped is not None:
            expected = _is_local_ip(addr.ipv4_mapped)
        else:
            expected = _is_local_ip(addr)
        assert addons._is_local_host(text) == expected, text


@given(_public_v6)
def test_public_ipv6_is_not_local(addr):
    assert not addons._is_local_host(str(addr))
    assert not addons._is_local_host(addr.exploded)


@given(st.lists(st.from_regex(r'[a-z0-9-]{1,10}', fullmatch=True), max_size=3), st.booleans())
def test_localhost_names_are_local(labels, trailing_dot):
    host = '.'.join(labels + ['localhost']) + ('.' if trailing_dot else '')
    assert addons._is_local_host(host)


_tld = st.from_regex(r'[a-z]{2,6}', fullmatch=True).filter(lambda t: t != 'localhost')
_label = st.from_regex(r'[a-z0-9]([a-z0-9-]{0,8}[a-z0-9])?', fullmatch=True)


@example('3.de')
@example('0.ad')
@given(st.builds(lambda labels, tld: '.'.join(labels + [tld]), st.lists(_label, min_size=1, max_size=3), _tld))
def test_registered_looking_domain_names_are_not_local(host):
    """A DNS name is never local just because it begins with a digit and its
    letters happen to be hex digits (``3.de``, ``1.cc``)."""
    assert not addons._is_local_host(host)


@given(st.text(max_size=40))
def test_is_local_host_never_raises(host):
    assert isinstance(addons._is_local_host(host.lower()), bool)


@given(_local_v4)
def test_logocheck_refuses_every_local_spelling(addr):
    for spelling in _spellings_v4(addr):
        assert not logocheck._is_public_url('https://%s/logo.png' % spelling.rstrip('.'))


@given(_public_v4)
def test_logocheck_accepts_public_ipv4(addr):
    assert logocheck._is_public_url('https://%s/logo.png' % addr)


# -- redact_url ----------------------------------------------------------

_secret = st.from_regex(r'[A-Za-z0-9]{12,24}', fullmatch=True)
_sensitive = st.sampled_from(sorted(server._SENSITIVE_QUERY_KEYS))
_benign = st.from_regex(r'x[a-z]{1,6}', fullmatch=True)


def _case(key, flips):
    return ''.join(c.upper() if f else c for c, f in zip(key, flips + [False] * len(key)))


@given(
    _secret,
    _sensitive,
    st.lists(st.booleans(), max_size=12),
    st.lists(st.tuples(_benign, st.just('v')), max_size=3),
    st.integers(0, 3),
    st.booleans(),
)
def test_secret_query_value_never_survives_redaction(secret, key, flips, others, position, encode_key):
    name = _case(key, flips)
    if encode_key:
        # `quote()` leaves ASCII letters alone, so escape explicitly:
        # `%74oken=` must still be recognised as `token=`.
        name = f'%{ord(name[0]):02X}' + name[1:]
    pairs = ['%s=%s' % pair for pair in others]
    pairs.insert(min(position, len(pairs)), '%s=%s' % (name, secret))
    url = 'http://host.example/path?' + '&'.join(pairs)
    assert secret not in server.redact_url(url)


@given(_secret, _secret, st.sampled_from(['http', 'https']))
def test_userinfo_never_survives_redaction(user, password, scheme):
    url = '%s://%s:%s@host.example:8080/p?a=b' % (scheme, user, password)
    out = server.redact_url(url)
    assert user not in out and password not in out
    assert urlsplit(out).hostname == 'host.example'


@given(st.one_of(st.text(), st.binary(), st.none(), st.integers()))
def test_redact_url_never_raises(value):
    assert isinstance(server.redact_url(value), str)
