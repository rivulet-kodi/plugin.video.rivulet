# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Protocol tests for lib.stremio.addons.

Reference: stremio-core src/types/addon/manifest.rs (Manifest::is_resource_supported),
src/addon_transport/http_transport/http_transport.rs (URL patterns), and
src/constants.rs URI_COMPONENT_ENCODE_SET (safe set: -_.!~*'()).
"""
import pytest

from lib.stremio.addons import (
    _MAX_RESPONSE_BYTES,
    ERROR_META_ID_PREFIX,
    AddonClient,
    AddonError,
    _base_type,
    _catalog_extra_names,
    addon_error_detail,
    addon_supports,
    build_resource_url,
    catalog_extra_options,
    catalog_required_extra_names,
    catalog_supports_extra,
    encode_extra,
    error_meta_category,
    is_error_meta,
    iter_catalogs,
    safe_url_for_log,
    validate_transport_url,
)
from tests.conftest import FakeResponse, FakeSession

# --- encode_extra ------------------------------------------------------


def test_encode_extra_single_pair():
    assert encode_extra([("skip", "100")]) == "skip=100"


def test_encode_extra_percent_encodes_space():
    assert encode_extra([("search", "breaking bad")]) == "search=breaking%20bad"


def test_encode_extra_joins_multiple_pairs_with_ampersand_in_order():
    result = encode_extra([("search", "breaking bad"), ("skip", "100")])
    assert result == "search=breaking%20bad&skip=100"


def test_encode_extra_preserves_order_reversed():
    result = encode_extra([("skip", "100"), ("search", "breaking bad")])
    assert result == "skip=100&search=breaking%20bad"


def test_encode_extra_safe_chars_untouched():
    # Safe set explicitly excluded from percent-encoding: -_.!~*'()
    safe = "-_.!~*'()"
    assert encode_extra([("id", safe)]) == "id=" + safe


def test_encode_extra_percent_encodes_reserved_chars():
    result = encode_extra([("id", "tt1234:1/2")])
    assert result == "id=tt1234%3A1%2F2"


def test_encode_extra_empty_list_is_empty_string():
    assert encode_extra([]) == ""


def test_encode_extra_encodes_name_too():
    result = encode_extra([("last videos ids", "a,b")])
    assert result == "last%20videos%20ids=a%2Cb"


# --- build_resource_url --------------------------------------------------


def test_build_resource_url_strips_manifest_json_suffix():
    url = build_resource_url(
        "https://v3-cinemeta.strem.io/manifest.json", "catalog", "movie", "top"
    )
    assert url == "https://v3-cinemeta.strem.io/catalog/movie/top.json"


def test_build_resource_url_without_manifest_suffix():
    url = build_resource_url("https://v3-cinemeta.strem.io", "catalog", "movie", "top")
    assert url == "https://v3-cinemeta.strem.io/catalog/movie/top.json"


def test_build_resource_url_no_extra_segment_when_extra_falsy():
    url = build_resource_url(
        "https://addon.example/manifest.json", "meta", "series", "tt1234567"
    )
    assert url == "https://addon.example/meta/series/tt1234567.json"


def test_build_resource_url_with_extra_list_of_pairs():
    url = build_resource_url(
        "https://v3-cinemeta.strem.io/manifest.json",
        "catalog",
        "movie",
        "top",
        extra=[("search", "breaking bad"), ("skip", "100")],
    )
    assert url == (
        "https://v3-cinemeta.strem.io/catalog/movie/top/"
        "search=breaking%20bad&skip=100.json"
    )


def test_build_resource_url_percent_encodes_id():
    url = build_resource_url(
        "https://addon.example/manifest.json", "meta", "series", "tt1234567:1:2"
    )
    assert url == "https://addon.example/meta/series/tt1234567%3A1%3A2.json"


# --- addon_supports --------------------------------------------------------


def _manifest(**overrides):
    base = {
        "id": "org.test.addon",
        "types": ["movie", "series"],
        "idPrefixes": ["tt"],
        "resources": ["catalog", "meta", "stream"],
    }
    base.update(overrides)
    return base


def test_addon_supports_short_form_uses_global_types_and_prefixes():
    manifest = _manifest()
    assert addon_supports(manifest, "meta", "movie", "tt1234567") is True


def test_addon_supports_short_form_type_not_in_global_types():
    manifest = _manifest()
    assert addon_supports(manifest, "meta", "channel", "tt1234567") is False


def test_addon_supports_short_form_id_prefix_mismatch():
    manifest = _manifest()
    assert addon_supports(manifest, "meta", "movie", "kitsu:1234") is False


def test_addon_supports_short_form_empty_global_prefixes_matches_any_id():
    manifest = _manifest(idPrefixes=[])
    assert addon_supports(manifest, "meta", "movie", "anything:1") is True


def test_addon_supports_resource_not_declared_returns_false():
    manifest = _manifest(resources=["catalog"])
    assert addon_supports(manifest, "stream", "movie", "tt1234567") is False


def test_addon_supports_long_form_own_types_and_prefixes():
    manifest = _manifest(
        resources=[
            "catalog",
            {"name": "meta", "types": ["movie"], "idPrefixes": ["tt"]},
        ]
    )
    assert addon_supports(manifest, "meta", "movie", "tt1234567") is True
    assert addon_supports(manifest, "meta", "series", "tt1234567") is False
    assert addon_supports(manifest, "meta", "movie", "kitsu:1") is False


def test_addon_supports_long_form_explicit_empty_id_prefixes_matches_any_id():
    manifest = _manifest(
        resources=[{"name": "meta", "types": ["movie"], "idPrefixes": []}]
    )
    assert addon_supports(manifest, "meta", "movie", "anything:1") is True


def test_addon_supports_long_form_explicit_empty_types_matches_nothing():
    manifest = _manifest(
        resources=[{"name": "meta", "types": [], "idPrefixes": ["tt"]}]
    )
    assert addon_supports(manifest, "meta", "movie", "tt1234567") is False


def test_addon_supports_long_form_absent_types_falls_back_to_global():
    manifest = _manifest(
        types=["movie", "series"],
        resources=[{"name": "meta", "idPrefixes": ["tt"]}],
    )
    assert addon_supports(manifest, "meta", "movie", "tt1234567") is True
    assert addon_supports(manifest, "meta", "channel", "tt1234567") is False


def test_addon_supports_long_form_absent_id_prefixes_falls_back_to_global():
    manifest = _manifest(
        idPrefixes=["tt"],
        resources=[{"name": "meta", "types": ["movie"]}],
    )
    assert addon_supports(manifest, "meta", "movie", "tt1234567") is True
    assert addon_supports(manifest, "meta", "movie", "kitsu:1") is False


def test_addon_supports_rid_none_skips_id_check_entirely():
    manifest = _manifest(idPrefixes=["tt"])
    # rid omitted -> only resource+type checked, id-prefix restriction bypassed
    assert addon_supports(manifest, "meta", "movie") is True
    assert addon_supports(manifest, "meta", "movie", None) is True


# --- iter_catalogs -----------------------------------------------------


def _addon(transport_url, catalogs, manifest_extra=None):
    manifest = {"id": "org.test", "catalogs": catalogs}
    if manifest_extra:
        manifest.update(manifest_extra)
    return {"transportUrl": transport_url, "manifest": manifest, "flags": {}}


def test_iter_catalogs_yields_all_when_no_extra_required():
    addons = [
        _addon(
            "https://a.example/manifest.json",
            [{"id": "top", "type": "movie", "name": "Top"}],
        )
    ]
    results = list(iter_catalogs(addons))
    assert len(results) == 1
    transport_url, manifest, catalog = results[0]
    assert transport_url == "https://a.example/manifest.json"
    assert manifest["id"] == "org.test"
    assert catalog["id"] == "top"


def test_iter_catalogs_filters_by_search_extra_modern_form():
    addons = [
        _addon(
            "https://a.example/manifest.json",
            [
                {
                    "id": "top",
                    "type": "movie",
                    "name": "Top",
                    "extra": [{"name": "skip", "isRequired": False}],
                },
                {
                    "id": "search",
                    "type": "movie",
                    "name": "Search",
                    "extra": [{"name": "search", "isRequired": False}],
                },
            ],
        )
    ]
    results = list(iter_catalogs(addons, extra_required="search"))
    assert len(results) == 1
    assert results[0][2]["id"] == "search"


def test_iter_catalogs_filters_by_search_extra_legacy_form():
    addons = [
        _addon(
            "https://a.example/manifest.json",
            [
                {"id": "top", "type": "movie", "name": "Top", "extraSupported": ["skip"]},
                {
                    "id": "search",
                    "type": "movie",
                    "name": "Search",
                    "extraSupported": ["search", "skip"],
                },
            ],
        )
    ]
    results = list(iter_catalogs(addons, extra_required="search"))
    assert len(results) == 1
    assert results[0][2]["id"] == "search"


def test_iter_catalogs_aggregates_across_multiple_addons():
    addons = [
        _addon("https://a.example/manifest.json", [{"id": "top", "type": "movie", "name": "Top"}]),
        _addon("https://b.example/manifest.json", [{"id": "trending", "type": "series", "name": "Trending"}]),
    ]
    results = list(iter_catalogs(addons))
    assert {r[0] for r in results} == {"https://a.example/manifest.json", "https://b.example/manifest.json"}
    assert len(results) == 2


def test_iter_catalogs_no_catalogs_yields_nothing():
    addons = [_addon("https://a.example/manifest.json", [])]
    assert list(iter_catalogs(addons)) == []


def test_iter_catalogs_filters_by_type():
    addons = [_addon("https://a.example/manifest.json", [
        {"id": "top", "type": "movie", "name": "Top"},
        {"id": "top", "type": "series", "name": "Top"},
        {"id": "cur", "type": "anime", "name": "Currently airing"},
    ])]

    results = list(iter_catalogs(addons, types={"movie"}))

    assert [c["type"] for _, _, c in results] == ["movie"]


def test_iter_catalogs_type_filter_accepts_several_types():
    # The Series row asks for series+tv together (see homewindow._TYPE_ROWS).
    addons = [_addon("https://a.example/manifest.json", [
        {"id": "top", "type": "movie", "name": "Top"},
        {"id": "top", "type": "series", "name": "Top"},
        {"id": "ch", "type": "tv", "name": "Channels"},
    ])]

    results = list(iter_catalogs(addons, types={"series", "tv"}))

    assert {c["type"] for _, _, c in results} == {"series", "tv"}


def test_iter_catalogs_no_type_filter_yields_every_type():
    addons = [_addon("https://a.example/manifest.json", [
        {"id": "top", "type": "movie", "name": "Top"},
        {"id": "top", "type": "series", "name": "Top"},
    ])]

    assert len(list(iter_catalogs(addons))) == 2


def test_iter_catalogs_type_filter_combines_with_extra_required():
    addons = [_addon("https://a.example/manifest.json", [
        {"id": "s", "type": "movie", "name": "Searchable", "extra": [{"name": "search"}]},
        {"id": "p", "type": "movie", "name": "Plain"},
        {"id": "s", "type": "series", "name": "Searchable", "extra": [{"name": "search"}]},
    ])]

    results = list(iter_catalogs(addons, extra_required="search", types={"movie"}))

    assert [(c["type"], c["name"]) for _, _, c in results] == [("movie", "Searchable")]


# --- _base_type ----------------------------------------------------------


def test_base_type_reduces_dotted_subtype_and_lowercases():
    assert _base_type("anime.movie") == "anime"
    assert _base_type("anime.series") == "anime"
    assert _base_type("TV") == "tv"
    assert _base_type("movie") == "movie"
    assert _base_type(None) == ""


# --- catalog_extra_options ----------------------------------------------


def test_catalog_extra_options_modern_form():
    catalog = {"extra": [{"name": "genre", "options": ["Action", "Comedy"]}]}
    assert catalog_extra_options(catalog, "genre") == ["Action", "Comedy"]


def test_catalog_extra_options_legacy_genres_fallback():
    catalog = {"genres": ["2026", "2025", "1920"]}
    assert catalog_extra_options(catalog, "genre") == ["2026", "2025", "1920"]


def test_catalog_extra_options_modern_wins_over_legacy():
    catalog = {
        "extra": [{"name": "genre", "options": ["Action"]}],
        "genres": ["Comedy"],
    }
    assert catalog_extra_options(catalog, "genre") == ["Action"]


def test_catalog_extra_options_undeclared_extra_returns_empty():
    catalog = {"extra": [{"name": "search"}]}
    assert catalog_extra_options(catalog, "genre") == []


def test_catalog_extra_options_declared_without_options_returns_empty():
    catalog = {"extra": [{"name": "genre"}]}
    assert catalog_extra_options(catalog, "genre") == []


def test_catalog_extra_options_none_catalog_returns_empty():
    assert catalog_extra_options(None, "genre") == []


def test_catalog_extra_options_non_dict_catalog_returns_empty():
    assert catalog_extra_options(["not", "a", "dict"], "genre") == []


def test_catalog_extra_options_options_as_string_not_list_returns_empty():
    catalog = {"extra": [{"name": "genre", "options": "Action"}]}
    assert catalog_extra_options(catalog, "genre") == []


def test_catalog_extra_options_preserves_order_and_dedupes():
    catalog = {"extra": [{"name": "genre", "options": ["2026", "2025", "2026", "2025"]}]}
    assert catalog_extra_options(catalog, "genre") == ["2026", "2025"]


def test_catalog_extra_options_stringifies_int_options():
    catalog = {"extra": [{"name": "year", "options": [2026, 2025, 1920]}]}
    assert catalog_extra_options(catalog, "year") == ["2026", "2025", "1920"]


def test_catalog_extra_options_real_cinemeta_year_catalog_shape():
    catalog = {
        "type": "movie",
        "id": "year",
        "extra": [
            {"name": "genre", "options": ["2026", "2025", "1920"]},
            {"name": "skip"},
        ],
        "genres": ["2026", "2025", "1920"],
        "extraSupported": ["genre", "skip"],
    }
    assert catalog_extra_options(catalog, "genre") == ["2026", "2025", "1920"]


# --- catalog_supports_extra --------------------------------------------


def test_catalog_supports_extra_modern_array():
    catalog = {"id": "list", "extra": [{"name": "skip"}]}
    assert catalog_supports_extra(catalog, "skip") is True
    assert catalog_supports_extra(catalog, "genre") is False


def test_catalog_supports_extra_legacy_extra_supported():
    catalog = {"id": "top", "extraSupported": ["search", "genre", "skip"]}
    assert catalog_supports_extra(catalog, "skip") is True


def test_catalog_supports_extra_counts_a_required_prop_as_supported():
    catalog = {"id": "search", "extra": [{"name": "search", "isRequired": True}]}
    assert catalog_supports_extra(catalog, "search") is True


def test_catalog_supports_extra_legacy_extra_required_only():
    catalog = {"id": "search", "extraRequired": ["search"]}
    assert catalog_supports_extra(catalog, "search") is True


@pytest.mark.parametrize("catalog", [None, "nope", 42, {}, {"extra": "nope"}])
def test_catalog_supports_extra_never_raises_on_malformed_input(catalog):
    assert catalog_supports_extra(catalog, "skip") is False


# --- catalog_required_extra_names --------------------------------------


def test_catalog_required_extra_names_modern_is_required_true():
    catalog = {"extra": [{"name": "search", "isRequired": True}]}
    assert catalog_required_extra_names(catalog) == {"search"}


def test_catalog_required_extra_names_modern_is_required_false_not_picked_up():
    catalog = {"extra": [{"name": "search", "isRequired": False}]}
    assert catalog_required_extra_names(catalog) == set()


def test_catalog_required_extra_names_modern_is_required_absent_not_picked_up():
    catalog = {"extra": [{"name": "skip"}]}
    assert catalog_required_extra_names(catalog) == set()


def test_catalog_required_extra_names_legacy_extra_required():
    catalog = {"extraRequired": ["search"]}
    assert catalog_required_extra_names(catalog) == {"search"}


def test_catalog_required_extra_names_unions_modern_and_legacy():
    catalog = {
        "extra": [{"name": "search", "isRequired": True}],
        "extraRequired": ["genre"],
    }
    assert catalog_required_extra_names(catalog) == {"search", "genre"}


def test_catalog_required_extra_names_none_catalog_returns_empty():
    assert catalog_required_extra_names(None) == set()


def test_catalog_required_extra_names_non_dict_catalog_returns_empty():
    assert catalog_required_extra_names(["not", "a", "dict"]) == set()


def test_catalog_required_extra_names_extra_as_string_returns_empty():
    assert catalog_required_extra_names({"extra": "search"}) == set()


def test_catalog_required_extra_names_extra_required_as_string_returns_empty():
    assert catalog_required_extra_names({"extraRequired": "search"}) == set()


def test_catalog_required_extra_names_non_dict_entries_in_extra_ignored():
    catalog = {"extra": ["search", None, {"name": "genre", "isRequired": True}]}
    assert catalog_required_extra_names(catalog) == {"genre"}


def test_catalog_required_extra_names_empty_or_none_names_ignored():
    catalog = {
        "extra": [{"name": None, "isRequired": True}, {"isRequired": True}],
        "extraRequired": ["", None],
    }
    assert catalog_required_extra_names(catalog) == set()


def test_catalog_required_extra_names_search_only_catalog_real_shape():
    catalog = {
        "type": "movie",
        "id": "search",
        "name": "Foo Search",
        "extra": [{"name": "search", "isRequired": True}, {"name": "skip"}],
    }
    assert catalog_required_extra_names(catalog) == {"search"}


def test_catalog_required_extra_names_does_not_confuse_with_catalog_extra_names():
    catalog = {
        "type": "movie",
        "id": "search",
        "name": "Foo Search",
        "extra": [{"name": "search", "isRequired": True}, {"name": "skip"}],
    }
    assert _catalog_extra_names(catalog) == {"search", "skip"}
    assert catalog_required_extra_names(catalog) == {"search"}


# --- AddonClient -----------------------------------------------------------


MANIFEST_URL = "https://addon.example/manifest.json"


def test_addon_client_session_does_not_send_default_requests_user_agent():
    # Torrentio's Cloudflare front 403s "python-requests/X.Y.Z" on every
    # resource while serving any other UA (issue #57): the real Session
    # must carry the addon's own UA, not requests' default.
    client = AddonClient()
    ua = client.session.headers["User-Agent"]
    assert ua == "plugin.video.rivulet"
    assert "python-requests" not in ua


def test_addon_client_manifest_returns_dict():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_json_response({"id": "org.test", "name": "Test"})]
    )
    manifest = client.manifest(MANIFEST_URL)
    assert manifest == {"id": "org.test", "name": "Test"}
    assert client.session.calls[0]["url"] == MANIFEST_URL


def test_addon_client_catalog_unwraps_metas():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_json_response({"metas": [{"id": "tt1", "name": "Movie 1"}]})]
    )
    metas = client.catalog("https://addon.example", "movie", "top")
    # A preview without a type takes the catalog's.
    assert metas == [{"id": "tt1", "name": "Movie 1", "type": "movie"}]


def test_addon_client_catalog_tolerates_missing_metas_key():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({})])
    metas = client.catalog("https://addon.example", "movie", "top")
    assert metas == []


def test_addon_client_catalog_raises_addon_error_on_list_envelope():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response([])])
    with pytest.raises(AddonError):
        client.catalog("https://addon.example", "movie", "top")


def test_addon_client_catalog_tolerates_null_metas_key():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({"metas": None})])
    assert client.catalog("https://addon.example", "movie", "top") == []



def test_addon_client_meta_unwraps_meta_key():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_json_response({"meta": {"id": "tt1", "name": "Movie 1"}})]
    )
    meta = client.meta("https://addon.example", "movie", "tt1")
    assert meta == {"id": "tt1", "name": "Movie 1"}


def test_addon_client_meta_tolerates_missing_meta_key():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({})])
    meta = client.meta("https://addon.example", "movie", "tt1")
    assert meta is None


def test_addon_client_meta_raises_addon_error_on_non_dict_meta_value():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({"meta": "x"})])
    with pytest.raises(AddonError):
        client.meta("https://addon.example", "movie", "tt1")


def test_addon_client_streams_tolerates_missing_streams_key():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({})])
    assert client.streams("https://addon.example", "movie", "tt1") == []


def test_addon_client_streams_unwraps_streams_key():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_json_response({"streams": [{"url": "https://x/y.mp4"}]})]
    )
    assert client.streams("https://addon.example", "movie", "tt1") == [
        {"url": "https://x/y.mp4"}
    ]


def test_addon_client_subtitles_tolerates_missing_subtitles_key():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({})])
    assert client.subtitles("https://addon.example", "movie", "tt1") == []


def test_addon_client_subtitles_unwraps_subtitles_key():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_json_response({"subtitles": [{"id": "os:1", "lang": "en", "url": "https://x/y.vtt"}]})]
    )
    subs = client.subtitles("https://addon.example", "movie", "tt1")
    assert subs == [{"id": "os:1", "lang": "en", "url": "https://x/y.vtt"}]


def test_addon_client_raises_addon_error_on_http_failure():
    client = AddonClient()
    client.session = FakeSession(responses=[_error_response(500)])
    with pytest.raises(AddonError):
        client.catalog("https://addon.example", "movie", "top")


def test_addon_client_raises_addon_error_on_connection_failure():
    import requests

    client = AddonClient()
    client.session = FakeSession(exc=requests.exceptions.ConnectionError("refused"))
    with pytest.raises(AddonError):
        client.manifest(MANIFEST_URL)


def test_addon_client_raises_addon_error_on_invalid_json():
    client = AddonClient()
    client.session = FakeSession(responses=[_invalid_json_response()])
    with pytest.raises(AddonError):
        client.manifest(MANIFEST_URL)


def _json_response(data, status_code=200):
    class _Resp:
        ok = status_code < 400
        headers = {}

        def __init__(self):
            self.status_code = status_code

        def raise_for_status(self):
            if not self.ok:
                import requests

                raise requests.exceptions.HTTPError("%s error" % self.status_code)

        def json(self):
            return data

        def iter_content(self, chunk_size=None):
            import json as _json

            yield _json.dumps(data).encode("utf-8")

        def close(self):
            pass

    return _Resp()


def _error_response(status_code):
    return _json_response({}, status_code=status_code)


def _invalid_json_response():
    class _Resp:
        ok = True
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            raise ValueError("invalid json")

        def iter_content(self, chunk_size=None):
            yield b"not valid json"

        def close(self):
            pass

    return _Resp()


# --- validate_transport_url -------------------------------------------------


@pytest.mark.parametrize('url,expected', [
    ('https://v3-cinemeta.strem.io/manifest.json', 'https://v3-cinemeta.strem.io/manifest.json'),
    ('https://192.0.2.1/manifest.json', 'https://192.0.2.1/manifest.json'),  # HTTPS is fine for any host, public IP included
    ('http://localhost/manifest.json', 'http://localhost/manifest.json'),
    ('http://LOCALHOST/manifest.json', 'http://localhost/manifest.json'),  # host normalized to lowercase
    ('http://127.0.0.1:11470/manifest.json', 'http://127.0.0.1:11470/manifest.json'),
    ('http://[::1]:11470/manifest.json', 'http://[::1]:11470/manifest.json'),
    ('http://192.168.1.5/manifest.json', 'http://192.168.1.5/manifest.json'),   # private (RFC 1918)
    ('http://169.254.1.1/manifest.json', 'http://169.254.1.1/manifest.json'),   # link-local (RFC 3927)
    ('http://[fe80::1]/manifest.json', 'http://[fe80::1]/manifest.json'),       # link-local (RFC 4291)
], ids=[
    'public-https', 'https-public-ip', 'localhost', 'localhost-mixed-case',
    'loopback-v4', 'loopback-v6', 'private-v4', 'link-local-v4', 'link-local-v6',
])
def test_validate_transport_url_accepts(url, expected):
    assert validate_transport_url(url) == expected


@pytest.mark.parametrize('url', [
    'http://example.com/manifest.json',
    'http://8.8.8.8/manifest.json',
    'https://user:pass@example.com/manifest.json',
    'https://token@example.com/manifest.json',
    'file:///etc/passwd',
    'plugin://plugin.video.rivulet/play',
    'https:///manifest.json',
    'https://example.com:notaport/manifest.json',
    'https://example.com/manifest.json#frag',
    'ftp://example.com/manifest.json',
], ids=[
    'plaintext-public-host', 'plaintext-public-ip', 'userinfo-user-pass',
    'userinfo-token-only', 'file-scheme', 'plugin-scheme', 'missing-host',
    'malformed-port', 'fragment', 'unsupported-scheme',
])
def test_validate_transport_url_rejects(url):
    with pytest.raises(AddonError) as exc_info:
        validate_transport_url(url)
    assert url not in str(exc_info.value)


def test_validate_transport_url_normalizes_scheme_and_host_case():
    url = validate_transport_url('HTTPS://Addon.Example/manifest.json')
    assert url == 'https://addon.example/manifest.json'


def test_validate_transport_url_preserves_path_and_query():
    url = validate_transport_url('https://addon.example/catalog/movie/top.json?skip=100')
    assert url == 'https://addon.example/catalog/movie/top.json?skip=100'


# --- safe_url_for_log --------------------------------------------------------


def test_safe_url_for_log_strips_userinfo_path_query_fragment():
    url = 'https://user:token@addon.example:8443/manifest.json?api_key=SECRET#frag'
    assert safe_url_for_log(url) == 'https://addon.example:8443'


def test_safe_url_for_log_normalizes_scheme_and_host_case():
    assert safe_url_for_log('HTTP://Addon.Example/x') == 'http://addon.example'


def test_safe_url_for_log_keeps_ipv6_brackets():
    assert safe_url_for_log('http://[::1]:11470/manifest.json') == 'http://[::1]:11470'


@pytest.mark.parametrize('url', [
    'not a url at all \t\n',
    'https:///manifest.json',
    'https://example.com:notaport/manifest.json',
    '',
])
def test_safe_url_for_log_returns_sentinel_for_unparseable_urls(url):
    assert safe_url_for_log(url) == '<invalid-url>'


# --- AddonClient enforces validate_transport_url ----------------------------


def test_addon_client_rejects_plaintext_public_host_before_any_request():
    client = AddonClient()
    client.session = FakeSession()  # no queued responses: a real GET would fail the test
    with pytest.raises(AddonError):
        client.manifest('http://example.com/manifest.json')
    assert client.session.calls == []


def test_addon_client_error_message_never_repeats_full_url_or_query_token():
    import requests

    secret_url = 'https://addon.example/manifest.json?api_key=SECRET-TOKEN'
    client = AddonClient()
    client.session = FakeSession(
        exc=requests.exceptions.ConnectionError(
            'Failed to establish a new connection: ' + secret_url
        )
    )
    with pytest.raises(AddonError) as exc_info:
        client.manifest(secret_url)
    message = str(exc_info.value)
    assert 'SECRET-TOKEN' not in message
    assert 'api_key' not in message
    assert message == 'GET https://addon.example failed: ConnectionError'


def test_addon_client_error_message_uses_http_status_category():
    from tests.conftest import FakeResponse

    client = AddonClient()
    client.session = FakeSession(responses=[FakeResponse(status_code=500)])
    with pytest.raises(AddonError) as exc_info:
        client.catalog('https://addon.example', 'movie', 'top')
    assert str(exc_info.value) == 'GET https://addon.example failed: HTTP 500'


def test_addon_client_invalid_json_error_message_is_safe():
    client = AddonClient()
    client.session = FakeSession(responses=[_invalid_json_response()])
    with pytest.raises(AddonError) as exc_info:
        client.manifest('https://addon.example/manifest.json?api_key=SECRET')
    message = str(exc_info.value)
    assert 'SECRET' not in message
    assert message == 'GET https://addon.example returned invalid JSON'


# --- AddonError.category / addon_error_detail --------------------------------


def test_get_json_http_error_attaches_http_status_category():
    from tests.conftest import FakeResponse

    client = AddonClient()
    client.session = FakeSession(responses=[FakeResponse(status_code=404)])
    with pytest.raises(AddonError) as exc_info:
        client.manifest(MANIFEST_URL)
    exc = exc_info.value
    assert exc.category == 'HTTP 404'
    assert str(exc) == 'GET https://addon.example failed: HTTP 404'


def test_get_json_connection_error_attaches_exception_class_name_category():
    import requests

    client = AddonClient()
    client.session = FakeSession(exc=requests.exceptions.ConnectionError('refused'))
    with pytest.raises(AddonError) as exc_info:
        client.manifest(MANIFEST_URL)
    exc = exc_info.value
    assert exc.category == 'ConnectionError'
    assert str(exc) == 'GET https://addon.example failed: ConnectionError'


def test_get_json_invalid_json_attaches_invalid_json_category():
    client = AddonClient()
    client.session = FakeSession(responses=[_invalid_json_response()])
    with pytest.raises(AddonError) as exc_info:
        client.manifest(MANIFEST_URL)
    exc = exc_info.value
    assert exc.category == 'invalid JSON'
    assert str(exc) == 'GET https://addon.example returned invalid JSON'


def test_addon_error_detail_includes_category_when_present():
    exc = AddonError('irrelevant message text', category='HTTP 404')
    assert addon_error_detail(exc) == 'AddonError (HTTP 404)'


def test_addon_error_detail_plain_type_name_when_no_category():
    assert addon_error_detail(AddonError('x')) == 'AddonError'


def test_addon_error_detail_bare_class_name_for_non_addon_exception():
    assert addon_error_detail(ValueError('boom')) == 'ValueError'


def test_addon_error_detail_never_leaks_url_credentials_path_or_query():
    secret_url = 'https://user:token@addon.example/manifest.json?api_key=SECRET-TOKEN'
    client = AddonClient()
    client.session = FakeSession(
        exc=Exception('connection refused while fetching ' + secret_url)
    )
    with pytest.raises(Exception) as exc_info:
        client.session.get(secret_url)
    detail = addon_error_detail(exc_info.value)
    assert 'SECRET-TOKEN' not in detail
    assert 'api_key' not in detail
    assert 'token@addon.example' not in detail
    assert secret_url not in detail
    assert detail == 'Exception'


# --- _get_json response-size cap ----------------------------------------


class _SizedResp:
    """Stand-in for a streamed `requests.Response` with a controllable
    `Content-Length` header and chunked body, used to prove
    `AddonClient._get_json()` (lib/stremio/addons.py) rejects an
    oversized addon response instead of buffering it whole - a huge
    catalog body used to OOM this addon's process on ~1 GB-RAM ARM Kodi
    boxes before any size check ever ran.
    """

    ok = True
    status_code = 200

    def __init__(self, chunks, content_length=None):
        self._chunks = list(chunks)
        self.headers = {} if content_length is None else {"Content-Length": str(content_length)}
        self.closed = False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=None):
        yield from self._chunks

    def close(self):
        self.closed = True


def test_addon_client_rejects_response_with_oversized_content_length_header():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_SizedResp([b"{}"], content_length=_MAX_RESPONSE_BYTES + 1)]
    )
    with pytest.raises(AddonError) as exc_info:
        client.manifest(MANIFEST_URL)
    assert exc_info.value.category == 'response too large'


def test_addon_client_rejects_oversized_chunked_body_without_content_length():
    oversized_chunk = b"a" * (_MAX_RESPONSE_BYTES + 1)
    client = AddonClient()
    client.session = FakeSession(responses=[_SizedResp([oversized_chunk])])
    with pytest.raises(AddonError) as exc_info:
        client.manifest(MANIFEST_URL)
    assert exc_info.value.category == 'response too large'


def test_addon_client_parses_normal_sized_chunked_body():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_SizedResp([b'{"id": "org.test"}'])]
    )
    assert client.manifest(MANIFEST_URL) == {"id": "org.test"}


# --- mid-body failures stay AddonErrors ----------------------------------


class _StallingResp(_SizedResp):
    """A streamed response whose body dies after the headers landed: yields
    its chunks, then raises `error` from inside `iter_content()` - exactly
    where `requests` surfaces a read timeout, reset or truncated chunked
    body on a real `stream=True` response."""

    def __init__(self, chunks, error):
        super().__init__(chunks)
        self._error = error

    def iter_content(self, chunk_size=None):
        yield from self._chunks
        raise self._error


@pytest.mark.parametrize('error_name', ['ConnectionError', 'ChunkedEncodingError', 'ContentDecodingError'])
def test_get_json_body_stream_failure_is_an_addon_error_with_a_safe_category(error_name):
    """`iter_content()` raises `requests` exceptions OUTSIDE the
    `get()`/`raise_for_status()` guard. Unwrapped they escaped every
    `except AddonError` site - the first one aborted a whole search."""
    import requests

    error = getattr(requests.exceptions, error_name)('Read timed out. token=SECRET')
    response = _StallingResp([b'{"metas": ['], error)
    client = AddonClient()
    client.session = FakeSession(responses=[response])

    with pytest.raises(AddonError) as exc_info:
        client.catalog('https://addon.example/manifest.json?token=SECRET', 'movie', 'top')

    exc = exc_info.value
    assert exc.category == error_name
    assert 'SECRET' not in str(exc)
    assert str(exc) == 'GET https://addon.example failed mid-stream: %s' % error_name
    assert response.closed is True


# --- addon-synthesised error placeholders (AIOStreams `aiostreamserror.`) ---


def _error_placeholder(description='404 - Not Found', title='[X] AIOStreams'):
    """The meta `StremioTransformer.createErrorMeta` builds in AIOStreams."""
    import json
    from urllib.parse import quote

    payload = json.dumps({'errorTitle': title, 'errorDescription': description}, separators=(',', ':'))
    return {
        'id': ERROR_META_ID_PREFIX + quote(payload, safe=''),
        'name': title,
        'description': description,
        'type': 'movie',
    }


def test_is_error_meta_recognises_the_placeholder_and_nothing_else():
    assert is_error_meta(_error_placeholder()) is True
    assert is_error_meta({'id': 'tt0111161', 'name': 'The Shawshank Redemption'}) is False
    assert is_error_meta({'name': 'no id'}) is False
    assert is_error_meta({'id': 12345}) is False
    assert is_error_meta(None) is False
    assert is_error_meta('aiostreamserror.x') is False


@pytest.mark.parametrize('description,expected', [
    ('404 - Not Found', 'addon reported error (HTTP 404)'),
    ('  503', 'addon reported error (HTTP 503)'),
    ('429: Too Many Requests', 'addon reported error (HTTP 429)'),
    ('Request timed out after https://user:pw@host/x', 'addon reported error'),
    ('4041 odd', 'addon reported error'),
    ('404x', 'addon reported error'),
    ('\u0664\u0660\u0664 - Arabic-Indic digits', 'addon reported error'),
    ('', 'addon reported error'),
    (None, 'addon reported error'),
])
def test_error_meta_category_copies_only_a_leading_ascii_status_code(description, expected):
    meta = {'id': ERROR_META_ID_PREFIX + 'x', 'description': description}
    assert error_meta_category(meta) == expected


def test_error_meta_category_tolerates_a_non_dict():
    assert error_meta_category(None) == 'addon reported error'


def test_catalog_that_is_only_an_error_placeholder_raises_addon_error():
    """HTTP 200 + a lone placeholder is a FAILED request, not a 1-title
    catalog (the "1 results" coverflow)."""
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'metas': [_error_placeholder('404 - Not Found')]})])

    with pytest.raises(AddonError) as exc_info:
        client.catalog('https://addon.example/manifest.json', 'movie', 'search', extra=[('search', 'batman')])

    exc = exc_info.value
    assert exc.category == 'addon reported error (HTTP 404)'
    assert addon_error_detail(exc) == 'AddonError (addon reported error (HTTP 404))'
    assert 'batman' not in str(exc)
    assert 'Not Found' not in str(exc)


def test_catalog_with_several_identical_placeholders_still_raises():
    placeholder = _error_placeholder()
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'metas': [placeholder, dict(placeholder)]})])

    with pytest.raises(AddonError):
        client.catalog('https://addon.example/manifest.json', 'movie', 'top')


def test_catalog_drops_placeholders_appended_after_real_entries():
    """AIOStreams appends its error entries behind whatever DID load
    (partial failure): keep the titles, lose the placeholder."""
    real = [{'id': 'tt1', 'name': 'One'}, {'id': 'tt2', 'name': 'Two'}]
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'metas': real + [_error_placeholder('Request timed out')]})])

    assert client.catalog('https://addon.example/manifest.json', 'movie', 'top') == _typed(real)


def _typed(metas, ctype='movie'):
    return [dict(meta, type=meta.get('type') or ctype) if isinstance(meta, dict) else meta for meta in metas]


def test_catalog_without_placeholders_is_returned_untouched():
    real = [{'id': 'tt1', 'name': 'One'}, 'not-a-dict', {'name': 'no id'}]
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'metas': real})])

    # Non-dict items are skipped like upstream `VecSkipError`.
    assert client.catalog('https://addon.example/manifest.json', 'movie', 'top') == _typed([real[0], real[2]])


def test_a_preview_keeps_its_own_type():
    real = [{'id': 'tt1', 'name': 'One', 'type': 'series'}, {'id': 'tt2', 'name': 'Two'}]
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'metas': real})])

    assert [m['type'] for m in client.catalog('https://addon.example/manifest.json', 'movie', 'top')] == ['series', 'movie']


def test_empty_catalog_is_still_an_empty_list_not_an_error():
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'metas': []})])

    assert client.catalog('https://addon.example/manifest.json', 'movie', 'search') == []


def test_meta_that_is_an_error_placeholder_raises_addon_error():
    """`views._fetch_meta()` takes the first usable answer: a placeholder
    returned as the meta would beat a good one from a later addon."""
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'meta': _error_placeholder('500 - Server Error')})])

    with pytest.raises(AddonError) as exc_info:
        client.meta('https://addon.example/manifest.json', 'movie', 'tt1')

    assert exc_info.value.category == 'addon reported error (HTTP 500)'


def test_meta_that_is_a_real_meta_is_returned():
    meta = {'id': 'tt1', 'name': 'One', 'type': 'movie'}
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response({'meta': meta})])

    assert client.meta('https://addon.example/manifest.json', 'movie', 'tt1') == meta


# --- hostile addon data ---------------------------------------------------


@pytest.mark.parametrize("body", [["x"], {"name": "no id"}, {"id": 5}])
def test_addon_client_manifest_rejects_a_malformed_manifest(body):
    client = AddonClient()
    client.session = FakeSession(responses=[_json_response(body)])
    with pytest.raises(AddonError):
        client.manifest(MANIFEST_URL)


def test_type_confused_manifest_fields_never_raise():
    manifest = {
        "id": "x",
        "catalogs": ["x", {"type": ["movie"], "id": "a", "extraSupported": 5}],
        "resources": [5, {"name": "stream", "types": 3, "idPrefixes": [1]}],
        "idPrefixes": [1],
    }
    descriptor = {"transportUrl": "https://a.example/manifest.json", "manifest": manifest}
    assert list(iter_catalogs([descriptor, "junk"], types={"movie"})) == []
    assert list(iter_catalogs([descriptor, "junk"], extra_required="search")) == []
    assert addon_supports(manifest, "stream", "movie", "tt1") is False


def test_get_json_turns_recursion_error_into_addon_error():
    client = AddonClient()

    class Deep(FakeResponse):
        def iter_content(self, chunk_size=None):
            yield b"[" * 200000

    client.session = FakeSession(responses=[Deep()])
    with pytest.raises(AddonError):
        client.manifest(MANIFEST_URL)


def test_redirect_to_plaintext_public_host_is_refused():
    client = AddonClient()
    client.session = FakeSession(
        responses=[FakeResponse(status_code=302, headers={"Location": "http://evil.example/manifest.json"})]
    )
    with pytest.raises(AddonError):
        client.manifest(MANIFEST_URL)
    assert len(client.session.calls) == 1


def test_redirect_to_https_is_followed():
    client = AddonClient()
    client.session = FakeSession(
        responses=[
            FakeResponse(status_code=301, headers={"Location": "https://other.example/manifest.json"}),
            _json_response({"id": "org.moved"}),
        ]
    )
    assert client.manifest(MANIFEST_URL) == {"id": "org.moved"}


def test_addon_client_worker_thread_gets_its_own_session_and_releases_it():
    """`requests.Session` is not thread-safe: a fan-out worker must not use
    the session the client was built with, and gets the same User-Agent."""
    import threading

    client = AddonClient()
    seen = {}

    def _worker():
        session = client._active_session()
        seen['session'] = session
        seen['again'] = client._active_session()
        seen['ua'] = session.headers['User-Agent']
        client._release_worker_session()
        seen['after'] = client._worker_sessions.session

    thread = threading.Thread(target=_worker)
    thread.start()
    thread.join()

    assert client._active_session() is client.session
    assert seen['session'] is not client.session
    assert seen['again'] is seen['session']
    assert seen['ua'] == client.session.headers['User-Agent']
    assert seen['after'] is None


def test_addon_client_substituted_session_is_used_from_worker_threads():
    import threading

    client = AddonClient()
    client.session = FakeSession([])
    seen = []
    thread = threading.Thread(target=lambda: seen.append(client._active_session()))
    thread.start()
    thread.join()

    assert seen == [client.session]


def test_get_field_drops_non_dict_list_items_like_vec_skip_error():
    client = AddonClient()
    client.session = FakeSession(
        responses=[_json_response({"metas": [{"id": "a"}, "junk", None, 3, {"id": "b"}]})]
    )
    assert client._get_field(MANIFEST_URL, "metas", "list") == [{"id": "a"}, {"id": "b"}]


def test_redirect_from_public_host_to_loopback_is_refused():
    """A public addon must not steer the device at the local engine."""
    client = AddonClient()
    client.session = FakeSession(
        responses=[FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1:11470/abc/remove"})]
    )
    with pytest.raises(AddonError):
        client.manifest(MANIFEST_URL)
    assert len(client.session.calls) == 1


def test_redirect_between_local_hosts_is_followed():
    client = AddonClient()
    client.session = FakeSession(
        responses=[
            FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1:2/manifest.json"}),
            _json_response({"id": "org.local"}),
        ]
    )
    assert client.manifest("http://localhost:1/manifest.json") == {"id": "org.local"}


def test_build_resource_url_keeps_the_transport_query_after_the_path():
    assert (
        build_resource_url("https://h/manifest.json?x=1", "catalog", "movie", "top")
        == "https://h/catalog/movie/top.json?x=1"
    )
    assert build_resource_url("https://h/a/?x=1", "meta", "movie", "tt1") == "https://h/a/meta/movie/tt1.json?x=1"


def test_ipv4_mapped_public_address_is_not_local():
    with pytest.raises(AddonError):
        validate_transport_url("http://[::ffff:8.8.8.8]/manifest.json")
    validate_transport_url("http://[::ffff:192.168.1.5]/manifest.json")


@pytest.mark.parametrize("host", [
    "127.1", "2130706433", "0x7f.1", "0177.0.0.1", "localhost.", "foo.localhost", "10.1", "0xa.1.1.1",
    "1.2.3.4.5",
])
def test_legacy_and_numeric_looking_hosts_are_local_or_refused(host):
    from lib.stremio.addons import _is_local_host

    assert _is_local_host(host) is True


@pytest.mark.parametrize("host", ["8.8.8.8", "134744072", "0x8.8.8.8", "example.com", "localhost.example.com"])
def test_public_spellings_are_not_local(host):
    from lib.stremio.addons import _is_local_host

    assert _is_local_host(host) is False


@pytest.mark.parametrize("target", ["http://2130706433:11470/x", "http://127.1:11470/x", "http://localhost.:1/x"])
def test_redirect_from_public_host_to_legacy_loopback_spelling_is_refused(target):
    client = AddonClient()
    client.session = FakeSession(responses=[FakeResponse(status_code=302, headers={"Location": target})])
    with pytest.raises(AddonError):
        client.manifest(MANIFEST_URL)
    assert len(client.session.calls) == 1
