# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Tests for lib.ui.router: sys.argv -> action dispatch, exercised against
the shared fake xbmc/xbmcgui/xbmcplugin/xbmcaddon/xbmcvfs stubs in
tests/kodistubs (no real Kodi runtime, no network, no subprocess).

router.py only imports xbmc/xbmcgui/xbmcplugin (and lib.ui.player/views)
lazily inside run()/_download_server_binary()/_fail_gracefully() - never at
module scope - so a bare `import lib.ui.router` needs no stubs at all for
its own pure helper (_parse_params). The actual URL-building/stream-token
logic (url_for/decode_stream) lives in lib.ui.urlutil, which
has no Kodi dependency at all and is exercised directly below, without
load_router().

For run() dispatch, router.run() resolves `from lib.ui import player,
views` via a plain getattr() on the already-imported `lib.ui` package
object (see tests/kodistubs/install.py's docstring) - if that attribute
already exists, Python's import machinery never touches sys.modules at
all. `load_router` exploits exactly that: it binds `lib.ui.views`/
`lib.ui.player` to a fresh `_Recorder` (see below) both in sys.modules and
as package attributes, so run() dispatches to *fakes* it can assert call
arguments against, without ever executing (or leaking an import of) the
real, heavier views.py/player.py. Both bindings are restored - popped if
originally absent - at teardown, same as the stub modules themselves.
"""
import base64
import contextlib
import json
import os
import subprocess
import sys
import types
import zlib
from urllib.parse import parse_qsl, urlencode, urlparse

import pytest

import lib.advancedsettings as advancedsettings
import lib.serverbin as serverbin
from lib.ui import urlutil
from tests.kodistubs import FakeListItem, install_kodi_stubs

_RELOAD_MODULE_NAMES = ('lib.ui.compat', 'lib.ui.uicommon', 'lib.ui.dialogs', 'lib.ui.router')

_MISSING = object()


class _Recorder:
    """Stand-in for lib.ui.views / lib.ui.player: any attribute access not
    explicitly overridden resolves to a callable that appends
    `(name, args, kwargs)` to `.calls` and returns None. Assign a specific
    attribute (e.g. `.home = my_func`) to override one action for a single
    test (e.g. to make it raise).
    """

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def _record(*args, **kwargs):
            self.calls.append((name, args, kwargs))
        return _record


@pytest.fixture
def load_router():
    """Factory fixture: `load_router(**config)` installs fresh stubs (via
    tests.kodistubs.install_kodi_stubs) reloading lib.ui.compat/
    lib.ui.uicommon/lib.ui.dialogs/lib.ui.router (the latter two for
    `_download_server_binary`'s `RivuletProgress`), additionally binding
    lib.ui.views/lib.ui.player to fresh `_Recorder`s, and returns a
    namespace with `.router`, `.compat`, `.uicommon`, `.dialogs`, `.env`,
    `.views`, `.player`. Every call is torn down automatically, in
    reverse order, at test end - including restoring the `lib.ui`
    package's `views`/`player` attributes and sys.modules entries exactly
    - so no other test file ever observes the fakes.
    """
    import lib.ui as ui_pkg

    with contextlib.ExitStack() as stack:
        def _load(addon_info=None, settings=None, localized=None, dialog_inputs=None,
                   cancel=False, monitor_abort=False, info_labels=None):
            ctx = stack.enter_context(install_kodi_stubs(
                reload=_RELOAD_MODULE_NAMES,
                addon_info=addon_info,
                settings=settings,
                localized=localized,
                info_labels=info_labels,
                dialog_inputs=dialog_inputs,
                cancel=cancel,
                monitor_abort=monitor_abort,
            ))

            saved_views_mod = sys.modules.get('lib.ui.views', _MISSING)
            saved_player_mod = sys.modules.get('lib.ui.player', _MISSING)
            saved_views_attr = getattr(ui_pkg, 'views', _MISSING)
            saved_player_attr = getattr(ui_pkg, 'player', _MISSING)

            def _restore():
                for name, saved in (('lib.ui.views', saved_views_mod), ('lib.ui.player', saved_player_mod)):
                    if saved is _MISSING:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = saved
                for attr, saved in (('views', saved_views_attr), ('player', saved_player_attr)):
                    if saved is _MISSING:
                        if hasattr(ui_pkg, attr):
                            delattr(ui_pkg, attr)
                    else:
                        setattr(ui_pkg, attr, saved)

            stack.callback(_restore)

            fake_views = _Recorder()
            fake_player = _Recorder()
            sys.modules['lib.ui.views'] = fake_views
            sys.modules['lib.ui.player'] = fake_player
            ui_pkg.views = fake_views
            ui_pkg.player = fake_player

            ctx.views = fake_views
            ctx.player = fake_player
            return ctx

        yield _load


# ---------------------------------------------------------------------------
# _parse_params
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('raw_qs, expected', [
    ('', {}),
    ('?', {}),
    ('action=home', {'action': 'home'}),
    ('?action=home&id=tt123', {'action': 'home', 'id': 'tt123'}),
    ('a=1&a=2', {'a': '1'}),
    ('title=Foo%20Bar%20%26%20Baz', {'title': 'Foo Bar & Baz'}),
], ids=[
    'empty-string',
    'bare-question-mark',
    'no-leading-question-mark',
    'leading-question-mark-is-stripped',
    'repeated-key-collapses-to-first',
    'percent-encoded-value-is-decoded',
])
def test_parse_params(load_router, raw_qs, expected):
    ctx = load_router()
    assert ctx.router._parse_params(raw_qs) == expected


# ---------------------------------------------------------------------------
# url_for / decode_stream (lib.ui.urlutil - pure, no Kodi
# dependency, no router/dispatch state)
# ---------------------------------------------------------------------------


def test_url_for_builds_plugin_url_with_action_and_params():
    url = urlutil.url_for('plugin://plugin.video.rivulet/', 'meta', type='movie', id='tt123')

    assert url.startswith('plugin://plugin.video.rivulet/?')
    assert parse_qsl(urlparse(url).query) == [('action', 'meta'), ('type', 'movie'), ('id', 'tt123')]


def test_url_for_drops_none_and_empty_string_params():
    url = urlutil.url_for('plugin://plugin.video.rivulet/', 'search', q=None, extra='')

    assert parse_qsl(urlparse(url).query) == [('action', 'search')]


def test_url_for_preserves_kwarg_call_order_after_action():
    url = urlutil.url_for(
        'plugin://plugin.video.rivulet/', 'catalog',
        extra='skip=2', id='tt1', type='movie', transport='http://x/m.json',
    )

    assert parse_qsl(urlparse(url).query) == [
        ('action', 'catalog'),
        ('extra', 'skip=2'),
        ('id', 'tt1'),
        ('type', 'movie'),
        ('transport', 'http://x/m.json'),
    ]


def test_url_for_round_trips_special_characters_through_parse_params(load_router):
    ctx = load_router()
    tricky_id = 'Bad & Ugly: 2024 \u00dcn\u00efcode?/#'

    url = urlutil.url_for('plugin://plugin.video.rivulet/', 'meta', type='movie', id=tricky_id)
    query_string = urlparse(url).query

    assert ctx.router._parse_params(query_string) == {'action': 'meta', 'type': 'movie', 'id': tricky_id}


def _encode_stream(stream):
    """A pre-0.8.0 `stream=` token, as the classical directory listings
    wrote it (lib.ui.urlutil.decode_stream()'s docstring): base64url of
    zlib-deflated compact JSON. Production no longer writes these, so the
    encoder lives here, as the fixture builder for what must keep
    decoding."""
    payload = json.dumps(stream or {}, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(zlib.compress(payload, 1)).decode('ascii')


STREAM_SAMPLE = {
    'name': 'Stream4Me \U0001f3ac',
    'title': 'Movie.2024.2160p.HDR.x265-GROUP \U0001f525',
    'url': 'https://cdn.example.com/path?tok=abc123==&x=1',
    'infoHash': 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef',
    'behaviorHints': {'bingeGroup': 'rivulet|2160p|HDR', 'filename': 'movie (2024).mkv'},
}

# Deliberately chosen so that the STANDARD (non-urlsafe) base64 encoding of
# its COMPRESSED payload contains both '+' and '/' (verified out of band) -
# a regression guard for the token using the urlsafe base64 alphabet (required
# for the token to round-trip unmangled through url_for()'s urlencode()
# inside a plugin:// querystring) rather than plain b64encode. It is picked
# against the compressed bytes, not the raw JSON, because the token is
# deflated before base64-encoding.
STREAM_WITH_PLUS_AND_SLASH_BYTES = {'infoHash': '.ZhyiA4uoR{gna(t%mU<djA<Wt.GS}U8po/', 'n': 5}


def test_decode_stream_round_trips_unicode_and_nested_dict():
    token = _encode_stream(STREAM_SAMPLE)
    assert urlutil.decode_stream(token) == STREAM_SAMPLE


def test_decode_stream_empty_or_missing_token_returns_empty_dict():
    assert urlutil.decode_stream('') == {}
    assert urlutil.decode_stream(None) == {}


def test_decode_stream_garbage_base64_returns_empty_dict():
    assert urlutil.decode_stream('!!!not-valid-base64!!!') == {}


def test_decode_stream_valid_base64_invalid_utf8_returns_empty_dict():
    token = base64.urlsafe_b64encode(b'\xff\xfe\xfd').decode('ascii')
    assert urlutil.decode_stream(token) == {}


def test_decode_stream_valid_base64_non_json_returns_empty_dict():
    token = base64.urlsafe_b64encode(b'not json at all').decode('ascii')
    assert urlutil.decode_stream(token) == {}


def test_decode_stream_reads_the_urlsafe_alphabet_for_plus_slash_producing_payload():
    token = _encode_stream(STREAM_WITH_PLUS_AND_SLASH_BYTES)

    assert '+' not in token
    assert '/' not in token
    assert '-' in token
    assert '_' in token
    assert urlutil.decode_stream(token) == STREAM_WITH_PLUS_AND_SLASH_BYTES


def test_decode_stream_still_reads_a_legacy_uncompressed_token():
    """Tokens built before compression was introduced can still be sitting
    in Kodi's own directory cache after an upgrade; clicking one of those
    rows must keep playing rather than resolve to an empty stream."""
    legacy = base64.urlsafe_b64encode(
        json.dumps(STREAM_SAMPLE, separators=(',', ':')).encode('utf-8')
    ).decode('ascii')

    assert urlutil.decode_stream(legacy) == STREAM_SAMPLE


def test_decode_stream_valid_base64_deflate_garbage_returns_empty_dict():
    """A payload that is neither legacy JSON nor a valid deflate stream
    (zlib.error, which is not a ValueError) must not escape as an
    exception into the play action."""
    token = base64.urlsafe_b64encode(b'\x78\x9c not really deflate').decode('ascii')

    assert urlutil.decode_stream(token) == {}


def test_decode_stream_bounds_zlib_bomb_and_returns_empty_dict():
    """A ~1KB deflate stream of repeated bytes can inflate 1000:1; a token
    reaches decode_stream() straight off sys.argv (a favourite/.strm/skin
    widget URL) with no auth check, so an unbounded zlib.decompress()
    would let one crafted URL exhaust memory on the device running Kodi
    (TB-6). decode_stream() must bound the inflated size and reject the
    token instead, and must do so without ever materializing the full
    inflated payload."""
    import time
    import zlib as zlib_module

    bomb = zlib_module.compress(b'\x00' * (2 * 1024 * 1024), 9)
    token = base64.urlsafe_b64encode(bomb).decode('ascii')

    start = time.time()
    assert urlutil.decode_stream(token) == {}
    assert time.time() - start < 2.0


# ---------------------------------------------------------------------------
# run() dispatch: directory-listing / no-arg actions
# ---------------------------------------------------------------------------

DISPATCH_CASES = [
    pytest.param({'action': 'home'}, ('home', (), {}), id='home'),
    pytest.param({'action': 'login'}, ('login', (), {}), id='login'),
    pytest.param({'action': 'logout'}, ('logout', (), {}), id='logout'),
    # Note: the URL action string is literally 'settings' (not
    # 'open_settings') - only the view function it dispatches to is named
    # open_settings(). See final report re: the assignment's naming.
    pytest.param({'action': 'settings'}, ('open_settings', (), {}), id='settings-calls-open_settings'),
    pytest.param({'action': 'sync_addons_now'}, ('sync_addons_now', (), {}), id='sync_addons_now'),
]


@pytest.mark.parametrize('query_params, expected_call', DISPATCH_CASES)
def test_run_dispatches_to_matching_view(load_router, monkeypatch, query_params, expected_call):
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '7', '?' + urlencode(query_params)])

    ctx.router.run()

    assert ctx.views.calls == [expected_call]
    assert ctx.player.calls == []


def test_run_missing_action_defaults_to_home(load_router, monkeypatch):
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '7', ''])

    ctx.router.run()

    assert ctx.views.calls == [('home', (), {})]


def test_run_unknown_action_falls_back_to_home(load_router, monkeypatch):
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '7', '?action=some_future_action_v2'])

    ctx.router.run()

    assert ctx.views.calls == [('home', (), {})]


def test_run_removed_action_falls_back_to_home_rather_than_raising(load_router, monkeypatch):
    """'catalog' was a real dispatched action through v0.7.1. Now that the
    classical listing views are gone, a favourite or .strm file still
    pointing at it must land on the recovery home directory, not raise
    AttributeError."""
    ctx = load_router()
    monkeypatch.setattr(
        sys, 'argv',
        ['plugin://plugin.video.rivulet/', '7', '?' + urlencode({'action': 'catalog', 'type': 'movie', 'id': 'tt1'})],
    )

    ctx.router.run()

    assert ctx.views.calls == [('home', (), {})]


def test_run_sets_base_url_and_handle_from_argv(load_router, monkeypatch):
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '42', '?action=home'])

    ctx.router.run()

    assert ctx.router.BASE_URL == 'plugin://plugin.video.rivulet/'
    assert ctx.router.ADDON_HANDLE == 42


def test_run_with_empty_argv_falls_back_to_defaults(load_router, monkeypatch):
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', [])

    ctx.router.run()

    assert ctx.router.BASE_URL == 'plugin://plugin.video.rivulet/'
    assert ctx.router.ADDON_HANDLE == -1
    assert ctx.views.calls == [('home', (), {})]


def test_run_with_non_numeric_handle_falls_back_to_negative_one(load_router, monkeypatch):
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', 'not-a-number', '?action=home'])

    ctx.router.run()

    assert ctx.router.ADDON_HANDLE == -1
    assert ctx.router.BASE_URL == 'plugin://x/'


# ---------------------------------------------------------------------------
# run() dispatch: play (decodes the stream token first)
# ---------------------------------------------------------------------------


def test_run_play_decodes_stream_and_calls_player(load_router, monkeypatch):
    ctx = load_router()
    stream = {
        'name': 'Stream4Me',
        'title': '2160p HDR',
        'infoHash': 'deadbeef' * 5,
        'behaviorHints': {'bingeGroup': 'x'},
    }
    token = _encode_stream(stream)
    query = urlencode({'action': 'play', 'stream': token, 'type': 'movie', 'id': 'tt1'})
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '9', '?' + query])

    ctx.router.run()

    assert ctx.player.calls == [('play', (9, stream, 'movie', 'tt1'), {})]
    assert ctx.views.calls == []


def test_run_play_without_stream_param_decodes_to_empty_dict(load_router, monkeypatch):
    ctx = load_router()
    query = urlencode({'action': 'play', 'type': 'movie', 'id': 'tt1'})
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '9', '?' + query])

    ctx.router.run()

    assert ctx.player.calls == [('play', (9, {}, 'movie', 'tt1'), {})]


# ---------------------------------------------------------------------------
# run(): a handler exception never escapes - it logs and calls
# _fail_gracefully() instead (the router's last-resort guard).
# ---------------------------------------------------------------------------


def test_run_handler_exception_ends_directory_as_failed_and_logs_error(load_router, monkeypatch):
    ctx = load_router()

    def _raise():
        raise RuntimeError('boom')

    ctx.views.home = _raise
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '5', '?action=home'])

    ctx.router.run()  # must never propagate - that is the whole point of the guard

    xbmc_mod = sys.modules['xbmc']
    assert ctx.env.end_of_directory == [
        {'handle': 5, 'succeeded': False, 'updateListing': False, 'cacheToDisc': True}
    ]
    assert ctx.env.resolved == []
    assert any(
        level == xbmc_mod.LOGERROR and 'action "home" failed' in msg
        for msg, level in ctx.env.log_calls
    )


def test_run_handler_exception_on_play_resolves_url_as_failed(load_router, monkeypatch):
    ctx = load_router()

    def _raise(handle, stream, type_, id_):
        raise RuntimeError('boom')

    ctx.player.play = _raise
    token = _encode_stream({})
    query = urlencode({'action': 'play', 'stream': token, 'type': 'movie', 'id': 'tt1'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '5', '?' + query])

    ctx.router.run()

    assert ctx.env.end_of_directory == []
    assert len(ctx.env.resolved) == 1
    handle, succeeded, list_item = ctx.env.resolved[0]
    assert (handle, succeeded) == (5, False)
    assert isinstance(list_item, FakeListItem)


# ---------------------------------------------------------------------------
# _fail_gracefully() called directly
# ---------------------------------------------------------------------------


def test_fail_gracefully_ends_directory_for_non_play_action(load_router):
    ctx = load_router()
    ctx.router.ADDON_HANDLE = 11

    ctx.router._fail_gracefully('catalog')

    assert ctx.env.end_of_directory == [
        {'handle': 11, 'succeeded': False, 'updateListing': False, 'cacheToDisc': True}
    ]
    assert ctx.env.resolved == []
    assert [m for _, m, _, _ in ctx.env.notifications] == ['STR30032']


def test_fail_gracefully_resolves_url_false_for_play_action(load_router):
    ctx = load_router()
    ctx.router.ADDON_HANDLE = 11

    ctx.router._fail_gracefully('play')

    assert ctx.env.end_of_directory == []
    assert len(ctx.env.resolved) == 1
    handle, succeeded, list_item = ctx.env.resolved[0]
    assert (handle, succeeded) == (11, False)
    assert isinstance(list_item, FakeListItem)
    assert [m for _, m, _, _ in ctx.env.notifications] == ['STR30032']


# ---------------------------------------------------------------------------
# _download_server_binary() (action 'server_download')
# ---------------------------------------------------------------------------


def _record_progress_calls(monkeypatch, dialogs_mod):
    """Monkeypatches `lib.ui.dialogs.RivuletProgress`'s create()/update()/
    close() to record calls in the same (heading, message)/(percent,
    message)/count shape the old `xbmcgui.DialogProgress` fake exposed as
    `env.dialog_created`/`dialog_updates`/`dialog_closed_count`, while
    still delegating to the real implementation so `_download_server_
    binary`'s dialog is genuinely created/updated/closed against the
    fake window/controls too."""
    calls = types.SimpleNamespace(created=[], updated=[], closed=0)
    orig_create = dialogs_mod.RivuletProgress.create
    orig_update = dialogs_mod.RivuletProgress.update
    orig_close = dialogs_mod.RivuletProgress.close

    def create(self, heading, message=''):
        calls.created.append((heading, message))
        return orig_create(self, heading, message)

    def update(self, percent, message='', attempt='', stats=''):
        calls.updated.append((percent, message))
        return orig_update(self, percent, message, attempt, stats)

    def close(self):
        calls.closed += 1
        return orig_close(self)

    monkeypatch.setattr(dialogs_mod.RivuletProgress, 'create', create)
    monkeypatch.setattr(dialogs_mod.RivuletProgress, 'update', update)
    monkeypatch.setattr(dialogs_mod.RivuletProgress, 'close', close)
    return calls


def test_server_download_success_notifies_with_path_and_closes_dialog(load_router, monkeypatch):
    ctx = load_router(localized={30062: 'installed to %s'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=server_download'])
    progress = _record_progress_calls(monkeypatch, ctx.dialogs)

    calls = []

    def fake_install_binary(dest_dir, progress_cb=None):
        calls.append(dest_dir)
        progress_cb(0, 0)      # total falsy -> percent forced to 0
        progress_cb(150, 100)  # over 100% -> clamped via min(percent, 100)
        return os.path.join(dest_dir, 'rivulet-engine')

    monkeypatch.setattr(serverbin, 'install_binary', fake_install_binary)

    ctx.router.run()

    assert os.path.basename(calls[0]) == 'bin'
    expected_path = os.path.join(calls[0], 'rivulet-engine')
    assert progress.created == [('STR30061', '')]
    assert progress.updated == [(0, 'STR30061'), (100, 'STR30061')]
    assert progress.closed == 1
    assert ctx.env.notifications == [('Rivulet', 'installed to %s' % expected_path, 'info', 4000)]


def test_server_download_pumps_kodi_input_so_back_can_cancel(load_router, monkeypatch):
    """Kodi hands the script a queued Back only from inside `waitForAbort()`;
    the download callback must give it that chance or Cancel is dead."""
    ctx = load_router(localized={30062: 'installed to %s'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=server_download'])
    now = [100.0]
    monkeypatch.setattr(ctx.router.time, 'monotonic', lambda: now[0])
    pumps_seen = []

    def fake_install_binary(dest_dir, progress_cb=None):
        for _ in range(3):
            progress_cb(1, 10)  # same instant: throttled, no pump
        pumps_seen.append(ctx.env.monitor_abort_calls)
        now[0] += 1.0
        progress_cb(2, 10)  # a second later: pumps
        pumps_seen.append(ctx.env.monitor_abort_calls)
        return os.path.join(dest_dir, 'rivulet-engine')

    monkeypatch.setattr(serverbin, 'install_binary', fake_install_binary)

    ctx.router.run()

    assert pumps_seen == [0, 1]


def test_server_download_aborts_when_kodi_shuts_down_during_pump(load_router, monkeypatch):
    ctx = load_router(monitor_abort=True)
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=server_download'])
    now = [100.0]
    monkeypatch.setattr(ctx.router.time, 'monotonic', lambda: now[0])

    def fake_install_binary(dest_dir, progress_cb=None):
        now[0] += 1.0
        progress_cb(1, 10)
        raise AssertionError('download must stop at the first pump')  # pragma: no cover

    monkeypatch.setattr(serverbin, 'install_binary', fake_install_binary)

    ctx.router.run()

    assert ctx.env.notifications == [('Rivulet', 'STR30063', 'info', 4000)]


def test_server_download_no_asset_error_notifies_platform_and_logs_warning(load_router, monkeypatch):
    """The notification must tell the user what platform was actually
    detected (os_name/arch from serverbin.platform_key()), not just the
    bare 30064 string -- otherwise there's no way to tell a genuinely
    unsupported platform from a release that's simply missing an asset."""
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=server_download'])
    progress = _record_progress_calls(monkeypatch, ctx.dialogs)

    def fake_install_binary(dest_dir, progress_cb=None):
        raise serverbin.NoAssetError('no release asset for Linux/arm64')

    monkeypatch.setattr(serverbin, 'install_binary', fake_install_binary)
    monkeypatch.setattr(serverbin, 'platform_key', lambda: ('Linux', 'arm64'))
    xbmc_mod = sys.modules['xbmc']

    ctx.router.run()

    assert [msg for _, msg, _, _ in ctx.env.notifications] == ['STR30064 (Linux/arm64)']
    assert any(
        level == xbmc_mod.LOGWARNING and 'router: server_download:' in msg
        for msg, level in ctx.env.log_calls
    )
    assert progress.closed == 1
    assert ctx.env.end_of_directory == []
    assert ctx.env.resolved == []


def test_server_download_unsupported_platform_error_notifies_and_logs_warning(load_router, monkeypatch):
    """UnsupportedPlatformError is a DownloadError subclass but a sibling of
    NoAssetError -- it must be caught by its own, earlier clause (rather
    than falling into the generic DownloadError branch) and notify the
    dedicated 30091 message."""
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=server_download'])
    progress = _record_progress_calls(monkeypatch, ctx.dialogs)

    def fake_install_binary(dest_dir, progress_cb=None):
        raise serverbin.UnsupportedPlatformError('exec() is forbidden on Android 10+')

    monkeypatch.setattr(serverbin, 'install_binary', fake_install_binary)
    xbmc_mod = sys.modules['xbmc']

    ctx.router.run()

    assert [msg for _, msg, _, _ in ctx.env.notifications] == ['STR30091']
    assert any(
        level == xbmc_mod.LOGWARNING and 'router: server_download:' in msg
        for msg, level in ctx.env.log_calls
    )
    assert progress.closed == 1
    assert ctx.env.end_of_directory == []
    assert ctx.env.resolved == []


def test_server_download_download_error_notifies_and_logs_error(load_router, monkeypatch):
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=server_download'])
    progress = _record_progress_calls(monkeypatch, ctx.dialogs)

    def fake_install_binary(dest_dir, progress_cb=None):
        progress_cb(10, 100)
        raise serverbin.DownloadError('checksum mismatch for rivulet-engine_Linux_x86_64.tar.gz')

    monkeypatch.setattr(serverbin, 'install_binary', fake_install_binary)
    xbmc_mod = sys.modules['xbmc']

    ctx.router.run()

    assert [msg for _, msg, _, _ in ctx.env.notifications] == ['STR30063']
    assert any(
        level == xbmc_mod.LOGERROR and 'router: server_download failed:' in msg
        for msg, level in ctx.env.log_calls
    )
    assert progress.updated == [(10, 'STR30061')]
    assert progress.closed == 1


def test_server_download_user_cancel_mid_download_exits_silently(load_router, monkeypatch):
    """RivuletProgress.iscanceled() is checked by the REAL progress_cb
    defined inside _download_server_binary() (not mocked here) - only
    install_binary() itself is faked, and it just drives that real
    callback, exactly like a real download loop would. iscanceled()
    itself is forced to True here rather than via a real BACK_ACTIONS
    onAction(), since the test has no handle on the dialog's window
    until _download_server_binary() creates it internally."""
    ctx = load_router()
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=server_download'])
    progress = _record_progress_calls(monkeypatch, ctx.dialogs)
    monkeypatch.setattr(ctx.dialogs.RivuletProgress, 'iscanceled', lambda self: True)

    def fake_install_binary(dest_dir, progress_cb=None):
        progress_cb(10, 100)  # real progress_cb sees iscanceled()=True and raises
        return os.path.join(dest_dir, 'rivulet-engine')  # never reached

    monkeypatch.setattr(serverbin, 'install_binary', fake_install_binary)

    ctx.router.run()

    # Cancel is the user's choice: no failure toast, no error log.
    assert ctx.env.notifications == []
    assert not any(level == sys.modules['xbmc'].LOGERROR for _msg, level in ctx.env.log_calls)
    assert progress.closed == 1


# ---------------------------------------------------------------------------
# _install_advancedsettings() (action 'advancedsettings_install')
# ---------------------------------------------------------------------------


def test_advancedsettings_install_success_notifies_restart_message(load_router, monkeypatch):
    ctx = load_router(addon_info={'path': 'special://xbmc/addons/plugin.video.rivulet'},
                      localized={30066: 'restart Kodi to apply'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=advancedsettings_install'])

    calls = []

    def fake_install(source_path, dest_path, shadow_paths=()):
        calls.append((source_path, dest_path, shadow_paths))
        return 'installed'

    monkeypatch.setattr(advancedsettings, 'install', fake_install)

    ctx.router.run()

    # Kodi 19 (no System.BuildVersion): the template with the <cache> block.
    # The active profile's own file shadows the master profile's.
    assert calls == [(
        '/fake-kodi-home/xbmc/addons/plugin.video.rivulet/resources/advancedsettings.xml',
        '/fake-kodi-home/masterprofile/advancedsettings.xml',
        ('/fake-kodi-home/profile/advancedsettings.xml',),
    )]
    assert ctx.env.notifications == [('Rivulet', 'restart Kodi to apply', 'info', 4000)]
    assert ctx.env.end_of_directory == []
    assert ctx.env.resolved == []
    assert ctx.views.calls == []
    assert ctx.player.calls == []


def test_advancedsettings_install_resolves_source_path_from_addon_install_path(load_router, monkeypatch):
    """The template is found through the add-on's own install path, so a
    system-wide or portable install (not under special://home/addons) works."""
    ctx = load_router(addon_info={'path': '/usr/share/kodi/addons/plugin.video.otherfork'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=advancedsettings_install'])

    calls = []

    def fake_install(source_path, dest_path, shadow_paths=()):
        calls.append(source_path)
        return 'installed'

    monkeypatch.setattr(advancedsettings, 'install', fake_install)

    ctx.router.run()

    assert calls == ['/usr/share/kodi/addons/plugin.video.otherfork/resources/advancedsettings.xml']


@pytest.mark.parametrize('build', ['21.2 (21.2.0) Git:20250101-abc', '22.0-RC1 Git:20261001-def'])
def test_advancedsettings_install_on_kodi21_plus_skips_the_ignored_cache_block(load_router, monkeypatch, build):
    """Kodi 21 moved <cache> to Settings > Services > Caching and ignores it
    in advancedsettings.xml: install the network-only template and say
    where the cache setting went, instead of claiming the cache applies."""
    ctx = load_router(info_labels={'System.BuildVersion': build},
                      addon_info={'path': 'special://home/addons/plugin.video.rivulet'},
                      localized={30627: 'installed - cache is in Settings'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=advancedsettings_install'])

    calls = []

    def fake_install(source_path, dest_path, shadow_paths=()):
        calls.append(source_path)
        return 'installed'

    monkeypatch.setattr(advancedsettings, 'install', fake_install)

    ctx.router.run()

    assert calls == ['/fake-kodi-home/home/addons/plugin.video.rivulet/resources/advancedsettings_kodi21.xml']
    assert ctx.env.notifications == [('Rivulet', 'installed - cache is in Settings', 'info', 4000)]


def test_advancedsettings_install_exists_notifies_merge_manually_message(load_router, monkeypatch):
    ctx = load_router(localized={30067: 'already exists - merge manually'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=advancedsettings_install'])

    monkeypatch.setattr(advancedsettings, 'install', lambda source_path, dest_path, shadow_paths=(): 'exists')

    ctx.router.run()

    assert ctx.env.notifications == [('Rivulet', 'already exists - merge manually', 'info', 4000)]
    assert ctx.env.end_of_directory == []
    assert ctx.env.resolved == []


def test_advancedsettings_install_error_notifies_failure_and_logs_error(load_router, monkeypatch):
    ctx = load_router(localized={30068: 'Failed to install advancedsettings.xml'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=advancedsettings_install'])

    def fake_install(source_path, dest_path, shadow_paths=()):
        raise advancedsettings.AdvancedSettingsError('disk full')

    monkeypatch.setattr(advancedsettings, 'install', fake_install)
    xbmc_mod = sys.modules['xbmc']

    ctx.router.run()

    assert ctx.env.notifications == [('Rivulet', 'Failed to install advancedsettings.xml', 'info', 4000)]
    assert any(
        level == xbmc_mod.LOGERROR and 'router: advancedsettings_install failed:' in msg
        for msg, level in ctx.env.log_calls
    )
    assert ctx.env.end_of_directory == []
    assert ctx.env.resolved == []


def test_advancedsettings_install_unwrapped_oserror_is_not_swallowed(load_router, monkeypatch):
    """_install_advancedsettings() only catches
    advancedsettings.AdvancedSettingsError (lib.advancedsettings.install()'s
    documented contract) - a plain OSError escaping install() by mistake
    must still surface via router.run()'s top-level guard instead of
    vanishing silently."""
    ctx = load_router(addon_info={'path': 'special://xbmc/addons/plugin.video.rivulet'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=advancedsettings_install'])

    def fake_install(source_path, dest_path, shadow_paths=()):
        raise OSError('unexpected raw OSError, not wrapped')

    monkeypatch.setattr(advancedsettings, 'install', fake_install)
    xbmc_mod = sys.modules['xbmc']

    ctx.router.run()

    assert ctx.env.end_of_directory == [
        {'handle': 7, 'succeeded': False, 'updateListing': False, 'cacheToDisc': True}
    ]
    assert ctx.env.resolved == []
    assert [msg for _, msg, _, _ in ctx.env.notifications] == ['STR30032']
    assert any(
        level == xbmc_mod.LOGERROR and 'action "advancedsettings_install" failed' in msg
        for msg, level in ctx.env.log_calls
    )


# ---------------------------------------------------------------------------
# Fresh-process import surface (finding 5b): every plugin:// call is a NEW
# Python process (native library resume, favourites, widgets, Settings
# RunPlugin buttons), so router.py must only import player.py/views.py
# from inside the specific dispatch closures that need them - never at
# module scope, and never for actions that don't use them.
# ---------------------------------------------------------------------------


def test_importing_router_alone_never_pulls_in_player_views_or_store():
    """A bare `import lib.ui.router` - what happens before ANY action is
    even dispatched - must never import lib.ui.player, lib.ui.views, or
    lib.store: those are pulled in by run()'s dispatch closures (do_play /
    _view_action()) only once the dispatched action actually needs them.
    Run in a fresh subprocess interpreter, not via load_router() - that
    fixture pre-fakes lib.ui.views/lib.ui.player in sys.modules for its own
    purposes (see its docstring) and would mask a regression here."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        'import sys\n'
        'import lib.ui.router\n'
        'assert "lib.ui.player" not in sys.modules, "lib.ui.player"\n'
        'assert "lib.ui.views" not in sys.modules, "lib.ui.views"\n'
        'assert "lib.store" not in sys.modules, "lib.store"\n'
    )
    result = subprocess.run(
        [sys.executable, '-c', code],
        cwd=repo_root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_run_dispatching_views_action_never_imports_player(load_router, monkeypatch):
    """Dispatching a views-backed action (e.g. 'home') must never import
    lib.ui.player - only do_play('play') does. load_router() pre-fakes
    both lib.ui.views and lib.ui.player in sys.modules (see module
    docstring) so a real import would normally be masked by the fake
    already sitting there; undo the player fake here so an accidental
    real import becomes observable again."""
    ctx = load_router()
    import lib.ui as ui_pkg
    sys.modules.pop('lib.ui.player', None)
    if hasattr(ui_pkg, 'player'):
        del ui_pkg.player
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '7', '?action=home'])

    ctx.router.run()

    assert 'lib.ui.player' not in sys.modules
    assert ctx.views.calls == [('home', (), {})]


def test_pair_key_opens_the_picker_and_not_the_player(load_router, monkeypatch):
    ctx = load_router()
    import lib.ui.pairwindow as pairwindow
    called = []
    monkeypatch.setattr(pairwindow, 'open_pair_picker', lambda: called.append('pair'))
    monkeypatch.setattr(sys, 'argv', ['plugin://plugin.video.rivulet/', '7', '?action=pair_key'])

    ctx.router.run()

    assert called == ['pair']
    assert ctx.player.calls == []
    assert ctx.views.calls == []


@pytest.mark.parametrize('setting_id,label_id', [
    ('ratings_omdb_key', 30453), ('ratings_mdblist_key', 30454),
])
def test_pair_key_setting_opens_that_key_directly(load_router, monkeypatch, setting_id, label_id):
    ctx = load_router()
    import lib.ui.pairwindow as pairwindow
    called = []
    monkeypatch.setattr(pairwindow, 'open_pair_picker', lambda: pytest.fail('opened chooser'))
    monkeypatch.setattr(pairwindow, 'pair_setting', lambda *args: called.append(args))
    monkeypatch.setattr(sys, 'argv', [
        'plugin://plugin.video.rivulet/', '7', '?action=pair_key&setting=' + setting_id,
    ])
    ctx.router.run()
    assert called == [(setting_id, 'STR%d' % label_id)]
    assert ctx.player.calls == []
    assert ctx.views.calls == []


def test_pair_key_unknown_setting_falls_back_without_writing(load_router, monkeypatch):
    ctx = load_router()
    import lib.ui.pairwindow as pairwindow
    called = []
    monkeypatch.setattr(pairwindow, 'open_pair_picker', lambda: called.append('picker'))
    monkeypatch.setattr(pairwindow, 'pair_setting', lambda *args: pytest.fail('paired arbitrary id'))
    monkeypatch.setattr(pairwindow, 'pair_value', lambda *a, **k: pytest.fail('opened pairing'))
    monkeypatch.setattr(ctx.compat.ADDON, 'setSetting', lambda *a: pytest.fail('wrote setting'))
    monkeypatch.setattr(sys, 'argv', [
        'plugin://plugin.video.rivulet/', '7', '?action=pair_key&setting=server_url',
    ])
    ctx.router.run()
    assert called == ['picker']


def test_skip_segments_about_shows_the_odbl_attribution(load_router, monkeypatch):
    ctx = load_router(localized={30695: 'About', 30694: 'Contains data from SkipDB', 30697: 'Read only'})
    monkeypatch.setattr(sys, 'argv', ['plugin://x/', '7', '?action=skip_segments_about'])
    shown = []
    import xbmcgui
    monkeypatch.setattr(xbmcgui.Dialog, 'ok', lambda self, heading, message: shown.append((heading, message)),
                        raising=False)

    ctx.router.run()

    assert shown == [('About', 'Contains data from SkipDB[CR][CR]Read only')]
