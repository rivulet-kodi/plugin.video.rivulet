# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Tests for URL resolution / `_resolve_playable_item()` / item metadata in
lib.ui.player.

Split from the original tests/test_player_buffer.py: this file keeps that
name (and the shared fixtures below, imported by its two siblings) as the
largest/original group. `_prebuffer_torrent()` polling/cancel/infoHash now
live in test_player_prebuffer.py; resume/now-playing/playback-callback
behavior lives in test_player_callbacks.py. This file covers `play()`/
`play_direct()`'s URL resolution (including non-torrent/server-dependent
streams and UnsupportedStreamError handling), ListItem metadata (title/
mimetype/mediatype, `item_meta` label/art/info/cast forwarding), subtitle
attachment, and the pure lib.ui.playbackmeta helpers.

This is the first Kodi-layer test file in the suite (everything else under
tests/ exercises the pure lib.stremio.*/lib.store layer with no xbmc
dependency). lib.ui.player imports xbmc/xbmcgui/xbmcplugin directly (see its
module docstring: "This module owns the only xbmc* calls involved in
actually starting playback"), and lib.ui.compat - which player.py imports
ADDON/L/notify/log from - additionally imports xbmcaddon/xbmcvfs and binds
`ADDON = xbmcaddon.Addon()` at module scope. None of those five modules
exist in this environment, so the `kodi_stubs` fixture below (a thin
wrapper over tests.kodistubs.install_kodi_stubs()) injects fakes into
sys.modules and (re)imports lib.ui.compat/lib.ui.player under them,
restoring sys.modules exactly on teardown so no other test file ever sees
the stubs.

Reference: lib/ui/player.py `_resolve_playable_item()` (shared by `play()`
and `play_direct()`). ServerClient is faked by monkeypatching the
`ServerClient` name player.py itself binds via `from lib.stremio.server
import ServerClient, ...` - that's the exact symbol `_server_client()`
calls to build the server object `play()` uses throughout.

STAGED-DIALOG REWORK: the "Preparing stream" DialogProgress used to be
three independent, untruthful pieces - `_wait_for_server()` and
`_prebuffer_torrent()` each created/closed their own dialog (so a stream
that hit both could flash two in a row), the connect-wait dialog's
message was the FAILURE string (30031) shown WHILE still trying, and the
metadata-wait percent was a flat, meaningless 0%. `_resolve_playable_item`
now owns ONE dialog for the whole resolve, threaded through every helper,
ticking real, monotonic stage bands: connect 0-10%, resolve ~15%,
metadata 20-35%, engine warm ~38%, buffer 40-100% (the only stage with a
real bytes-obtained/target ratio; see test_player_prebuffer.py). Buffering
also gains a live, best-effort speed/peers second line (same `/create`
poll the metadata stage already used) so a 2s retry pause is never silent.
"""
import contextlib

import pytest

from lib.ui import playbackmeta
from tests.kodistubs import install_kodi_stubs

INFO_HASH = 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef'

_RELOADED_MODULES = ('lib.ui.compat', 'lib.ui.player')


class _FakeProgressDialog:
    """Local stand-in for lib.ui.dialogs.RivuletProgress: mirrors the
    create/update/iscanceled/close surface lib.ui.player drives, recording
    into `env` the same way the old fake xbmcgui.DialogProgress did
    (dialog_created/dialog_updates/dialog_closed_count/
    dialog_iscanceled_calls), widened to the real four-argument
    update(percent, message, attempt, stats) shape. RivuletProgress's own
    window/panel wiring is exhaustively covered by tests/test_dialogs.py -
    this only needs to prove what lib.ui.player PASSES it.
    """

    def __init__(self, env):
        self._env = env

    def create(self, heading, message=''):
        self._env.dialog_created.append((heading, message))

    def update(self, percent, message='', attempt='', stats=''):
        self._env.dialog_updates.append((percent, message, attempt, stats))

    def iscanceled(self):
        self._env.dialog_iscanceled_calls += 1
        cancel = self._env.cancel
        return bool(cancel()) if callable(cancel) else bool(cancel)

    def close(self):
        self._env.dialog_closed_count += 1


def _make_fake_confirm(env, answers):
    """Local stand-in for lib.ui.dialogs.confirm(): records into
    `env.dialog_yesno_prompts` exactly like the old fake
    `xbmcgui.Dialog().yesno()` did, so existing count/emptiness
    assertions keep working unchanged."""
    queued = list(answers or [])

    def confirm(heading, body, yeslabel, nolabel):
        env.dialog_yesno_prompts.append((heading, body))
        return queued.pop(0) if queued else False

    return confirm


def _wire_player_dialogs(ctx, yesno_answers=None):
    """lib.ui.player imports RivuletProgress/confirm from lib.ui.dialogs at
    module scope (`from lib.ui.dialogs import RivuletProgress, confirm`);
    point those two names at the local fakes above instead of reloading
    lib.ui.uicommon/lib.ui.dialogs and driving a real WindowXMLDialog
    event loop from this file.

    Also stubs `_start_keepalive_pin` to a no-op: production spawns a real
    background thread there once pre-buffer decides to start (see
    `_KeepAlivePin` in lib.ui.player), which would otherwise run
    concurrently with - and non-deterministically race - the exact-call
    assertions every pre-buffer test in this suite makes against the fake
    ServerClient's `iter_front_calls`. Tests that want to exercise the pin
    itself re-point this name back at the real
    `lib.ui.player._start_keepalive_pin` (or drive `_KeepAlivePin`
    directly) instead of relying on this fixture's default.
    """
    ctx.env.dialog_iscanceled_calls = 0
    ctx.player.RivuletProgress = lambda: _FakeProgressDialog(ctx.env)
    ctx.player.confirm = _make_fake_confirm(ctx.env, yesno_answers)
    ctx.player._start_keepalive_pin = lambda *a, **k: None
    return ctx


@pytest.fixture
def kodi_stubs():
    """Install fresh stubs (via tests.kodistubs.install_kodi_stubs),
    (re)importing lib.ui.compat/lib.ui.player fresh against them, and
    yield the namespace directly (`.env`, `.player`, `.compat`) - every
    test in this file configures its scenario by mutating
    `kodi_stubs.env.addon.settings[...]`/`env.cancel`/`env.monitor_abort`
    after setup rather than via fixture arguments. Restored exactly at
    teardown so no other test file ever sees the stubs.

    `localized` supplies a real `%d`/`%d` template for #30090 ("attempt
    %d of %d") - lib.ui.player formats it with `%`, and the default
    'STR30090' fallback (see tests/kodistubs/fakes.py's
    `_DEFAULT_LOCALIZED` docstring) has no placeholders to receive the
    args.
    """
    with install_kodi_stubs(reload=_RELOADED_MODULES, localized={30090: 'attempt %d of %d'}) as ctx:
        yield _wire_player_dialogs(ctx)


# --- fake ServerClient ---------------------------------------------------


class _ServerScript:
    """Configurable stand-in for lib.stremio.server.ServerClient.

    Installed by monkeypatching the `ServerClient` name in lib.ui.player -
    exactly the symbol `_server_client()` calls (`from lib.stremio.server
    import ServerClient, ...`) to build the server object `play()` uses
    throughout.

    `iter_front_attempts` scripts successive calls to `iter_front()` (one
    entry per outer pre-buffer retry): each entry is either a list of
    chunk-byte-counts to yield (mirrors a real front Range read streaming
    in pieces, ending normally once exhausted - real iter_front() never
    raises once it has yielded ANY bytes, per its own docstring) or an
    Exception instance to raise immediately with zero bytes yielded (the
    "this attempt got nothing" case). Exhausted lists repeat the last
    entry, matching this file's other *_results scripting conventions.
    """

    def __init__(self, *, available=True, available_results=None, resolve_url='http://server/x/0',
                 resolve_error=None,
                 create_engine_result=None, create_engine_results=None, create_engine_error=None,
                 iter_front_attempts=None,
                 torrent_url_result=None):
        self.available = available
        self.available_results = list(available_results or [])
        self.resolve_url = resolve_url
        self.resolve_error = resolve_error
        self.create_engine_result = {} if create_engine_result is None else create_engine_result
        self.create_engine_results = list(create_engine_results or [])
        self.create_engine_error = create_engine_error
        self.iter_front_attempts = list(iter_front_attempts or [])
        self.torrent_url_result = torrent_url_result
        self.is_available_calls = 0
        self.create_engine_calls = []
        self.create_engine_trackers = []
        self.iter_front_calls = []
        self.iter_front_start_bytes = []
        self.iter_front_trackers = []
        self.torrent_url_calls = []

    def build_class(self):
        script = self

        class FakeServerClient:
            def __init__(self, base_url):
                self.base_url = base_url

            def is_available(self):
                idx = script.is_available_calls
                script.is_available_calls += 1
                if script.available_results:
                    results = script.available_results
                    return results[idx] if idx < len(results) else results[-1]
                return script.available

            def resolve_stream(self, stream):
                if script.resolve_error is not None:
                    raise script.resolve_error
                return script.resolve_url

            def create_engine(self, info_hash, timeout=None, trackers=None):
                script.create_engine_calls.append(info_hash)
                script.create_engine_trackers.append(trackers)
                if script.create_engine_error is not None:
                    raise script.create_engine_error
                results = script.create_engine_results
                if not results:
                    return script.create_engine_result
                idx = len(script.create_engine_calls) - 1
                return results[idx] if idx < len(results) else results[-1]

            def iter_front(self, info_hash, file_idx, want_bytes, chunk_size=1048576, timeout=60, start_byte=0,
                           trackers=None):
                script.iter_front_calls.append((info_hash, file_idx, want_bytes))
                script.iter_front_start_bytes.append(start_byte)
                script.iter_front_trackers.append(trackers)
                idx = len(script.iter_front_calls) - 1
                attempts = script.iter_front_attempts
                if not attempts:
                    return
                attempt = attempts[idx] if idx < len(attempts) else attempts[-1]
                if isinstance(attempt, Exception):
                    raise attempt
                yield from attempt

            def torrent_url(self, info_hash, file_idx, announce=None):
                script.torrent_url_calls.append((info_hash, file_idx, tuple(announce or ())))
                if script.torrent_url_result is not None:
                    return script.torrent_url_result
                return '%s/%s/%s' % (self.base_url, info_hash, file_idx)

        return FakeServerClient

    def install(self, monkeypatch, player):
        monkeypatch.setattr(player, 'ServerClient', self.build_class())
        return self


def _torrent_stream(**overrides):
    stream = {
        'infoHash': INFO_HASH,
        'announce': ['udp://tracker.example:80'],
        'title': 'Example Movie',
    }
    stream.update(overrides)
    return stream


def _resolved_one(env):
    assert len(env.resolved) == 1
    return env.resolved[0]


class _NullMonitor:
    """Minimal xbmc.Monitor stand-in for calling _prebuffer_torrent()
    directly, below the full play()/kodi_stubs stack: waitForAbort()
    never fires, so a single scripted attempt runs start to finish."""

    def waitForAbort(self, timeout=None):
        return False


# With the default _FakeAddon settings (buffer_mb=1, clamped up to the 5
# MiB floor by setting_int(minimum=5)), every test below that doesn't
# override buffer_mb targets this many bytes.
DEFAULT_TARGET_BYTES = 5 * 1024 * 1024




# --- non-torrent / non-buffered streams: still get real, if brief, feedback


def test_non_torrent_stream_shows_resolve_feedback_then_closes_without_prebuffer(kodi_stubs, monkeypatch):
    """A fully direct stream (no `_SERVER_DEPENDENT_KEYS` entry at all, so
    not even the connect stage applies) still gets the shared dialog's
    Resolving stage - no longer the old zero-feedback path - and torrent
    pre-buffer still never engages.
    """
    env = kodi_stubs.env
    script = _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)

    kodi_stubs.player.play(10, {'url': 'https://example.com/a.mp4'}, 'movie', 'tt10')

    assert script.is_available_calls == 0  # 'url' isn't a _SERVER_DEPENDENT_KEYS entry - no connect stage
    assert script.create_engine_calls == []
    assert script.iter_front_calls == []
    assert env.dialog_created == [('STR30080', '')]  # title falls back to '' - stream has no title/filename
    assert [percent for percent, _, _, _ in env.dialog_updates] == [15]  # resolve stage only
    assert env.dialog_closed_count == 1
    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (10, True)
    assert list_item.path == 'https://example.com/a.mp4'


def test_server_dependent_non_torrent_stream_shows_connect_and_resolve_stages(kodi_stubs, monkeypatch):
    """A server-dependent stream with no `infoHash` (e.g. a `ytId` stream)
    waits for the server (connect stage) and shows the resolve stage, but
    never engages torrent pre-buffering - `_prebuffer_torrent` is gated
    strictly on `infoHash`, unlike the connect wait above it.
    """
    env = kodi_stubs.env
    script = _ServerScript(
        available_results=[False, True],
        resolve_url='http://server/yt/xyz',
    ).install(monkeypatch, kodi_stubs.player)

    kodi_stubs.player.play(40, {'ytId': 'xyz', 'title': 'A YouTube Video'}, 'movie', 'tt40')

    assert script.is_available_calls == 2  # one miss, then up
    assert script.create_engine_calls == []
    assert script.iter_front_calls == []
    percents = [percent for percent, _, _, _ in env.dialog_updates]
    assert percents == [2, 15]  # one connect tick (min(10, 1*10//5)), then the fixed resolve tick
    assert env.dialog_closed_count == 1
    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (40, True)
    assert list_item.path == 'http://server/yt/xyz'


# --- UnsupportedStreamError: externalUrl/playerFrameUrl are a known -------
# --- limitation, not a fault - distinct notification + LOGINFO -----------


def test_unsupported_stream_error_notifies_30160_and_logs_loginfo_not_error(kodi_stubs, monkeypatch):
    """resolve_stream() raising UnsupportedStreamError (externalUrl/
    playerFrameUrl - see lib.stremio.server) must be handled distinctly
    from a generic broken-response failure: notify() shows the specific
    "only playable in the Stremio app" string (30160), not the generic
    "no playable stream" one (30030), and the failure is logged at
    LOGINFO (a known limitation) rather than LOGERROR (a fault)."""
    from lib.stremio.server import UnsupportedStreamError

    env = kodi_stubs.env
    _ServerScript(
        resolve_error=UnsupportedStreamError('externalUrl'),
    ).install(monkeypatch, kodi_stubs.player)

    kodi_stubs.player.play(50, {'externalUrl': 'https://example.com/watch'}, 'movie', 'tt50')

    assert [msg for _, msg, _, _ in env.notifications] == ['STR30160']
    loginfo = kodi_stubs.player.xbmc.LOGINFO
    logerror = kodi_stubs.player.xbmc.LOGERROR
    assert any(level == loginfo for _, level in env.log_calls)
    assert not any(level == logerror for _, level in env.log_calls)
    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (50, False)
    assert list_item.path == ''



def test_unsupported_stream_error_play_direct_no_player_play_sink(kodi_stubs, monkeypatch):
    """The same UnsupportedStreamError rejection (e.g. a direct `url`
    field rejected by lib.stremio.server._DIRECT_URL_SCHEMES - see
    lib.stremio.server.resolve_stream) must short-circuit play_direct()
    (the custom-window path) BEFORE any ListItem/metadata construction
    and before xbmc.Player().play() is ever called - only a failure
    notification, no player sink."""
    from lib.stremio.server import UnsupportedStreamError

    env = kodi_stubs.env
    _ServerScript(
        resolve_error=UnsupportedStreamError("Stream url scheme 'plugin' is not an allowed direct-playback scheme"),
    ).install(monkeypatch, kodi_stubs.player)

    result = kodi_stubs.player.play_direct({'url': 'plugin://evil'}, 'movie', 'tt51')

    assert result is False
    assert env.player_play_calls == []
    assert env.resolved == []  # play_direct never touches xbmcplugin.setResolvedUrl()
    assert [msg for _, msg, _, _ in env.notifications] == ['STR30160']



def test_unsupported_stream_error_log_and_notification_omit_embedded_secrets(kodi_stubs, monkeypatch):
    """A rejected direct url may embed a credential/token a malicious
    addon put there - lib.ui.player logs `%r` of the raised
    UnsupportedStreamError (see the `except UnsupportedStreamError`
    block in _resolve_playable_item) and shows a fixed notification
    string; neither may ever contain the secret. Uses the REAL
    lib.stremio.server._validate_direct_url() to produce the actual
    exception message a live rejection would carry."""
    from lib.stremio.server import UnsupportedStreamError, _validate_direct_url

    secret_url = 'plugin://user:SUPERSECRETPASS@evil.example.com/steal?token=SECRETTOKEN#frag'
    try:
        _validate_direct_url(secret_url)
        raise AssertionError('expected UnsupportedStreamError')
    except UnsupportedStreamError as exc:
        real_error = exc

    env = kodi_stubs.env
    _ServerScript(resolve_error=real_error).install(monkeypatch, kodi_stubs.player)

    kodi_stubs.player.play(61, {'url': secret_url}, 'movie', 'tt61')

    logged_text = ' '.join(msg for msg, _level in env.log_calls)
    notified_text = ' '.join(msg for _, msg, _, _ in env.notifications)
    for secret in ('SUPERSECRETPASS', 'SECRETTOKEN', 'steal', 'frag', 'evil.example.com'):
        assert secret not in logged_text
        assert secret not in notified_text
    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (61, False)

# --- ListItem hardening: setContentLookup/setMimeType/video-info (seek-exit fix) -


def test_play_disables_content_lookup_and_sets_mimetype_for_known_extension(kodi_stubs, monkeypatch):
    """The primary seek-exits-playback fix: `setContentLookup(False)` stops
    Kodi's own content-type HEAD probe, which races/aborts against the
    torrent engine re-priming a range on (re)open and seek. A known
    container extension additionally gets an explicit `setMimeType` so
    Kodi never needs that probe in the first place.
    """
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    stream = _torrent_stream(fileIdx=0, behaviorHints={'filename': 'My.Movie.2020.mkv'})
    kodi_stubs.player.play(30, stream, 'movie', 'tt30')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (30, True)
    assert list_item.content_lookup is False
    assert list_item.mimetype == 'video/x-matroska'


@pytest.mark.parametrize('behavior_hints', [
    None,                              # no behaviorHints key at all
    {},                                # behaviorHints present, no filename
    {'filename': 'readme.txt'},        # filename present, unrecognized extension
])
def test_play_leaves_mimetype_unset_for_unknown_or_absent_filename(kodi_stubs, monkeypatch, behavior_hints):
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    overrides = {'fileIdx': 0}
    if behavior_hints is not None:
        overrides['behaviorHints'] = behavior_hints
    kodi_stubs.player.play(31, _torrent_stream(**overrides), 'movie', 'tt31')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (31, True)
    assert list_item.mimetype is None
    # Kodi's own content-type probe must stay disabled regardless of
    # whether a MIME type could be derived.
    assert list_item.content_lookup is False


# --- inputstream.adaptive routing: HLS/DASH streams (bridge hint or url ---
# --- extension) get real segment/manifest handling instead of ffmpeg -----


def _stub_isa_available(monkeypatch, kodi_stubs, available=True, installed=None):
    """Wires `xbmc.getCondVisibility()` to answer ISA install/enabled
    checks: `available=True` answers both `System.HasAddon`/
    `System.AddonIsEnabled` True; `installed=False` (with `available`
    ignored) models "installed but disabled" - HasAddon True,
    AddonIsEnabled False."""
    has_addon = True if installed is None else installed
    enabled = available if installed is None else False

    def cond(condition):
        if condition == 'System.HasAddon(inputstream.adaptive)':
            return has_addon
        if condition == 'System.AddonIsEnabled(inputstream.adaptive)':
            return enabled
        return False

    monkeypatch.setattr(kodi_stubs.player.xbmc, 'getCondVisibility', cond)


def _stub_kodi_version(monkeypatch, kodi_stubs, build_version):
    monkeypatch.setattr(
        kodi_stubs.player.xbmc, 'getInfoLabel',
        lambda label: build_version if label == 'System.BuildVersion' else '',
    )


def test_adaptive_hls_stream_below_kodi21_sets_manifest_type_and_split_headers(kodi_stubs, monkeypatch):
    """Kodi 19/20: `inputstream.adaptive.manifest_type` is still required,
    and the header property is the pre-Kodi-22 split pair
    (stream_headers/manifest_headers), both holding the SAME urlencoded
    value."""
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://cdn.example/index.m3u8').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs)
    _stub_kodi_version(monkeypatch, kodi_stubs, '19.0 Git:abcdef')

    stream = {'url': 'https://cdn.example/index.m3u8',
              'behaviorHints': {'proxyHeaders': {'request': {'User-Agent': 'Rivulet'}}}}
    kodi_stubs.player.play(50, stream, 'movie', 'tt50')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (50, True)
    # No '|urlencoded-headers' suffix baked onto the path - ISA reads its
    # own Properties, not the path suffix.
    assert list_item.path == 'https://cdn.example/index.m3u8'
    assert list_item.properties['inputstream'] == 'inputstream.adaptive'
    assert list_item.properties['inputstream.adaptive.manifest_type'] == 'hls'
    assert list_item.properties['inputstream.adaptive.stream_headers'] == 'User-Agent=Rivulet'
    assert list_item.properties['inputstream.adaptive.manifest_headers'] == 'User-Agent=Rivulet'
    assert 'inputstream.adaptive.common_headers' not in list_item.properties
    # AES key requests only get headers through license_key below Kodi 22.
    assert list_item.properties['inputstream.adaptive.license_key'] == '|User-Agent=Rivulet|'
    assert list_item.mimetype == 'application/x-mpegURL'


def test_adaptive_dash_stream_kodi21_omits_manifest_type_property(kodi_stubs, monkeypatch):
    """Kodi 21 (Omega) dropped `manifest_type` (ISA sniffs the manifest
    itself); still Kodi <22 so headers stay the split pair."""
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://cdn.example/manifest.mpd').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs)
    _stub_kodi_version(monkeypatch, kodi_stubs, '21.0 Git:abcdef')

    stream = {'url': 'https://cdn.example/manifest.mpd', 'behaviorHints': {}}
    kodi_stubs.player.play(51, stream, 'movie', 'tt51')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (51, True)
    assert 'inputstream.adaptive.manifest_type' not in list_item.properties
    assert list_item.properties['inputstream'] == 'inputstream.adaptive'
    assert list_item.mimetype == 'application/dash+xml'
    # No proxyHeaders at all this time - no header Properties of any kind.
    assert 'inputstream.adaptive.stream_headers' not in list_item.properties
    assert 'inputstream.adaptive.common_headers' not in list_item.properties


def test_adaptive_stream_kodi22_uses_single_common_headers_property(kodi_stubs, monkeypatch):
    """Kodi 22 folded stream_headers/manifest_headers into one
    common_headers property."""
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://cdn.example/index.m3u8').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs)
    _stub_kodi_version(monkeypatch, kodi_stubs, '22.0 Git:abcdef')

    stream = {'url': 'https://cdn.example/index.m3u8',
              'behaviorHints': {'proxyHeaders': {'request': {'User-Agent': 'Rivulet'}}}}
    kodi_stubs.player.play(52, stream, 'movie', 'tt52')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (52, True)
    assert list_item.properties['inputstream.adaptive.common_headers'] == 'User-Agent=Rivulet'
    assert 'inputstream.adaptive.stream_headers' not in list_item.properties
    assert 'inputstream.adaptive.manifest_headers' not in list_item.properties
    assert 'inputstream.adaptive.license_key' not in list_item.properties


def test_adaptive_dash_stream_with_bridge_drm_sets_license_properties(kodi_stubs, monkeypatch):
    """Pluto TV's DASH is Widevine-encrypted: ISA refuses it ("Unhandled
    encrypted stream") unless the bridge's rivuletDrm reaches it."""
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://cdn.example/manifest.mpd').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs)
    _stub_kodi_version(monkeypatch, kodi_stubs, '21.0 Git:abcdef')

    stream = {'url': 'https://cdn.example/manifest.mpd',
              'behaviorHints': {
                  'proxyHeaders': {'request': {'User-Agent': 'Rivulet'}},
                  'rivuletDrm': {'type': 'com.widevine.alpha', 'license': 'https://lic|H=1|R{SSM}|'},
              }}
    kodi_stubs.player.play(53, stream, 'movie', 'tt53')

    _handle, _succeeded, list_item = _resolved_one(env)
    assert list_item.properties['inputstream.adaptive.license_type'] == 'com.widevine.alpha'
    assert list_item.properties['inputstream.adaptive.license_key'] == 'https://lic|H=1|R{SSM}|'


def test_adaptive_stream_uses_bridge_hint_even_when_url_has_no_manifest_extension(kodi_stubs, monkeypatch):
    """The S4Me bridge's own `behaviorHints.rivuletManifestType` hint
    (see resources/s4me_bridge/bridge_helpers.py's `is_adaptive_entry()`)
    routes through ISA even when the resolved url's own extension gives
    no clue at all (a bare, extensionless CDN url)."""
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://cdn.example/stream').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs)
    _stub_kodi_version(monkeypatch, kodi_stubs, '21.0 Git:abcdef')

    stream = {'url': 'https://cdn.example/stream', 'behaviorHints': {'rivuletManifestType': 'hls'}}
    kodi_stubs.player.play(53, stream, 'movie', 'tt53')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (53, True)
    assert list_item.properties['inputstream'] == 'inputstream.adaptive'
    assert list_item.mimetype == 'application/x-mpegURL'


def test_adaptive_stream_strips_embedded_pipe_headers_and_merges_into_isa_properties(kodi_stubs, monkeypatch):
    """Some addons/resolvers bake their own '|urlencoded=headers' suffix
    straight onto the resolved url (the same convention this module's
    own non-ISA branch bakes below). inputstream.adaptive never reads a
    path suffix - only its own Properties - so that suffix must be
    stripped off the ListItem path AND merged into the headers ISA
    actually gets, on top of any proxyHeaders.request already present."""
    env = kodi_stubs.env
    resolve_url = 'https://cdn.example/index.m3u8|Referer=https%3A%2F%2Fsite.example'
    _ServerScript(resolve_url=resolve_url).install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs)
    _stub_kodi_version(monkeypatch, kodi_stubs, '22.0 Git:abcdef')

    stream = {'url': resolve_url,
              'behaviorHints': {'proxyHeaders': {'request': {'User-Agent': 'Rivulet'}}}}
    kodi_stubs.player.play(55, stream, 'movie', 'tt55')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (55, True)
    assert list_item.path == 'https://cdn.example/index.m3u8'
    assert list_item.properties['inputstream'] == 'inputstream.adaptive'
    headers = dict(pair.split('=', 1) for pair in list_item.properties['inputstream.adaptive.common_headers'].split('&'))
    assert headers == {'User-Agent': 'Rivulet', 'Referer': 'https%3A%2F%2Fsite.example'}


def test_adaptive_stream_falls_back_to_direct_playback_when_isa_not_installed(kodi_stubs, monkeypatch):
    """No inputstream.adaptive at all: the existing pre-ISA path is used
    unchanged - headers baked as a '|urlencoded' path suffix, no ISA
    Properties, and no setMimeType (`.m3u8` isn't in playbackmeta's
    known-extension MIME table) - exactly today's behaviour for this
    stream shape, plus an informational log line."""
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://cdn.example/index.m3u8').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs, available=False)

    stream = {'url': 'https://cdn.example/index.m3u8',
              'behaviorHints': {'proxyHeaders': {'request': {'User-Agent': 'Rivulet'}}}}
    kodi_stubs.player.play(54, stream, 'movie', 'tt54')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (54, True)
    assert list_item.path == 'https://cdn.example/index.m3u8|User-Agent=Rivulet'
    assert list_item.properties == {}
    assert list_item.mimetype is None
    assert any(
        'inputstream.adaptive is unavailable' in msg and level == kodi_stubs.player.xbmc.LOGINFO
        for msg, level in env.log_calls
    )


def test_direct_stream_merges_embedded_pipe_headers_with_proxy_headers_once(kodi_stubs, monkeypatch):
    """A url already baking '|Referer=..' plus proxyHeaders.request must
    end with ONE '|' suffix carrying both (proxyHeaders winning a clash):
    Kodi splits at the first '|', so a second one garbles a value."""
    env = kodi_stubs.env
    resolve_url = 'https://cdn.example/x.mp4|Referer=https%3A%2F%2Fsite.example&User-Agent=Old'
    _ServerScript(resolve_url=resolve_url).install(monkeypatch, kodi_stubs.player)

    stream = {'url': resolve_url,
              'behaviorHints': {'proxyHeaders': {'request': {'User-Agent': 'Rivulet'}}}}
    kodi_stubs.player.play(57, stream, 'movie', 'tt57')

    _handle, _succeeded, list_item = _resolved_one(env)
    base, _, raw = list_item.path.partition('|')
    assert base == 'https://cdn.example/x.mp4'
    assert '|' not in raw
    assert dict(pair.split('=', 1) for pair in raw.split('&')) == {
        'Referer': 'https%3A%2F%2Fsite.example', 'User-Agent': 'Rivulet'}


def test_adaptive_stream_falls_back_when_isa_installed_but_disabled(kodi_stubs, monkeypatch):
    """`System.HasAddon` alone stopped implying "enabled" once Kodi
    started returning True for a merely-installed-but-disabled addon
    (xbmc/xbmc#16707) - `System.AddonIsEnabled` must ALSO be true."""
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://cdn.example/index.m3u8').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs, installed=True)

    stream = {'url': 'https://cdn.example/index.m3u8', 'behaviorHints': {}}
    kodi_stubs.player.play(55, stream, 'movie', 'tt55')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (55, True)
    assert list_item.properties == {}
    assert list_item.mimetype is None


def test_non_adaptive_stream_ignores_isa_entirely_even_when_available(kodi_stubs, monkeypatch):
    """A plain, non-adaptive stream must never touch ISA at all, even
    with inputstream.adaptive fully installed/enabled - the existing
    extension-based setMimeType path stays exactly as before."""
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)
    _stub_isa_available(monkeypatch, kodi_stubs)

    stream = _torrent_stream(fileIdx=0, behaviorHints={'filename': 'My.Movie.2020.mkv'})
    kodi_stubs.player.play(56, stream, 'movie', 'tt56')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (56, True)
    assert list_item.properties == {}
    assert list_item.mimetype == 'video/x-matroska'


def test_play_sets_title_and_mediatype_infolabels_for_movie(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    stream = _torrent_stream(fileIdx=0, behaviorHints={'filename': 'My.Movie.2020.mkv'})
    kodi_stubs.player.play(32, stream, 'movie', 'tt32')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (32, True)
    # This file's kodi_stubs fixture leaves System.BuildVersion unset, so
    # lib.ui.compat.set_video_info() takes the Kodi-19 legacy
    # ListItem.setInfo('video', {...}) path, recorded as legacy_info.
    assert list_item.legacy_info.get('title') == 'My.Movie.2020.mkv'
    assert list_item.legacy_info.get('mediatype') == 'movie'


def test_play_sets_episode_mediatype_for_series_stream(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    stream = _torrent_stream(fileIdx=0, behaviorHints={'filename': 'Show.S01E01.mkv'})
    kodi_stubs.player.play(33, stream, 'series', 'tt33:1:1')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (33, True)
    assert list_item.legacy_info.get('title') == 'Show.S01E01.mkv'
    assert list_item.legacy_info.get('mediatype') == 'episode'


# --- play_direct(): the custom-window direct-play path (lib.ui.streamswindow),
# --- sharing _resolve_playable_item() with play() above - only the final
# --- disposition differs (xbmc.Player().play() vs xbmcplugin.setResolvedUrl())


def test_play_direct_successful_resolution_starts_player_and_returns_true(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)

    result = kodi_stubs.player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt50')

    assert result is True
    assert len(env.player_play_calls) == 1
    url, list_item = env.player_play_calls[0]
    assert url == 'https://example.com/a.mp4'
    assert list_item.path == 'https://example.com/a.mp4'
    assert env.resolved == []  # play_direct never touches xbmcplugin.setResolvedUrl()


def test_play_direct_failed_resolution_returns_false_without_starting_player(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    # An empty resolve_stream() result is a resolution failure ("no url"),
    # the same honest-failure path play()'s own tests exercise.
    _ServerScript(resolve_url=None).install(monkeypatch, kodi_stubs.player)

    result = kodi_stubs.player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt51')

    assert result is False
    assert env.player_play_calls == []
    assert env.notifications == [('Rivulet', 'STR30030', 'info', 4000)]


# --- item_meta: OSD title/art/info forwarding (Defect A: "Not available" +
# --- placeholder art), and the improved torrent filename derivation that
# --- feeds both the title fallback and setMimeType -------------------------


def test_resolve_with_no_item_meta_uses_sanitized_stream_title_as_label_and_info_title(kodi_stubs, monkeypatch):
    """Defect A repro with no `item_meta` at all: a stream with nothing but
    a `title` - the common shape for a torrent with no
    `behaviorHints.filename` - must still reach Kodi's OSD with a real,
    sanitized title instead of the empty label/title that caused the
    live "Not available" bug. Addon-supplied titles routinely bake in
    CR/LF (see `lib.ui.streamswindow.onInit`'s identical sanitization).
    """
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)

    stream = {'url': 'https://example.com/a.mp4', 'title': 'Some\r\nTitle'}
    kodi_stubs.player.play(70, stream, 'movie', 'tt70')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (70, True)
    assert list_item.getLabel() == 'Some  Title'
    assert list_item.legacy_info.get('title') == 'Some  Title'


def test_resolve_with_full_item_meta_populates_label_art_and_info(kodi_stubs, monkeypatch):
    """The full `item_meta` contract: label/title come from
    `item_meta['label']` (not the stream's own `title`), art carries
    poster+thumb+fanart, and info carries
    plot/year/rating/genre/duration/mediatype/tvshowtitle - the actual
    fix for Defect A: `lib.ui.streamswindow` already knows all of this
    and now forwards it instead of letting the OSD show "Not available"
    and the default camera placeholder.
    """
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    item_meta = {
        'label': 'The Mandalorian - S01E02 Chapter 2',
        'art': {'poster': 'http://img/poster.jpg', 'fanart': 'http://img/fanart.jpg'},
        'meta': {
            'name': 'The Mandalorian',
            'description': 'A lone gunfighter...',
            'releaseInfo': '2019-2023',
            'imdbRating': '8.7',
            'genres': ['Action', 'Sci-Fi'],
            'runtime': '40 min',
        },
    }
    stream = _torrent_stream(fileIdx=0, title='ignored raw title')

    kodi_stubs.player.play(71, stream, 'series', 'tt71:1:2', item_meta=item_meta)

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (71, True)
    assert list_item.getLabel() == 'The Mandalorian - S01E02 Chapter 2'
    assert list_item.art.get('poster') == 'http://img/poster.jpg'
    assert list_item.art.get('thumb') == 'http://img/poster.jpg'
    assert list_item.art.get('fanart') == 'http://img/fanart.jpg'
    info = list_item.legacy_info
    assert info.get('title') == 'The Mandalorian - S01E02 Chapter 2'
    assert info.get('mediatype') == 'episode'
    assert info.get('tvshowtitle') == 'The Mandalorian'
    assert info.get('plot') == 'A lone gunfighter...'
    assert info.get('year') == 2019
    assert info.get('rating') == 8.7
    assert info.get('genre') == ['Action', 'Sci-Fi']
    assert info.get('duration') == 40 * 60

def test_plot_falls_back_to_the_streams_own_description_when_meta_has_none(kodi_stubs, monkeypatch):
    """Kodi's OSD info panel renders an empty plot as the literal "Not
    available" (Estuary's DialogSeekBar.xml binds
    `$INFO[VideoPlayer.Plot]` with `fallback="10005"`), and a catalog
    preview routinely carries no `description` at all - so a picked
    stream with a title/poster but no plot still looked broken on a real
    device. The stream's own parsed description (release name, size,
    seeders, provider) is the fallback.
    """
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    item_meta = {'label': 'Dune', 'meta': {'name': 'Dune'}}  # no description
    stream = _torrent_stream(fileIdx=0, title='Dune.2021.2160p.WEB-DL\nSeeds: 42')

    kodi_stubs.player.play(72, stream, 'movie', 'tt72', item_meta=item_meta)

    _handle, _succeeded, list_item = _resolved_one(env)
    plot = list_item.legacy_info.get('plot')
    assert plot  # never empty -> the OSD never shows "Not available"
    assert 'Dune.2021.2160p.WEB-DL' in plot
    assert '42 seeders' in plot


def test_explicit_item_meta_plot_wins_over_description_and_stream_fallback(kodi_stubs, monkeypatch):
    """A caller that knows the episode's own overview (DetailWindow) can
    pass it directly; it outranks both the show-level `description` and
    the stream-derived fallback."""
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    item_meta = {
        'label': 'Chapter 2',
        'plot': 'The Mandalorian returns the Child.',
        'meta': {'description': 'show-level blurb', 'tagline': 'This is the Way'},
    }

    kodi_stubs.player.play(73, _torrent_stream(fileIdx=0), 'series', 'tt73:1:2', item_meta=item_meta)

    _handle, _succeeded, list_item = _resolved_one(env)
    info = list_item.legacy_info
    assert info.get('plot') == 'The Mandalorian returns the Child.'
    assert info.get('plotoutline') == 'This is the Way'



def test_torrent_resolved_filename_from_create_stats_sets_correct_mimetype(kodi_stubs, monkeypatch):
    """Defect A/mime fix: a torrent's resolved playback URL
    (`http://host/<infoHash>/<fileIdx>`) carries no file extension of
    its own, so `playbackmeta.mime_for` could never derive a MIME type
    from it before. `playbackmeta.extract_file_name` recovers the real
    filename from the
    `/create` stats dict the metadata-wait loop already fetched (no
    extra HTTP round-trip), letting a torrent stream get a correct
    `setMimeType` (and a real title) exactly like a
    `behaviorHints.filename` stream always could.
    """
    env = kodi_stubs.env
    stream = _torrent_stream()  # fileIdx missing -> UNKNOWN_FILE_IDX
    files = [{'name': 'Some.Movie.2020.mkv', 'length': 500}]
    _ServerScript(
        resolve_url='http://server/x/-1',
        create_engine_result={'files': files},
        iter_front_attempts=[[600_000]],
        torrent_url_result='http://server/x/0',
    ).install(monkeypatch, kodi_stubs.player)

    kodi_stubs.player.play(72, stream, 'movie', 'tt72')

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (72, True)
    assert list_item.mimetype == 'video/x-matroska'
    assert list_item.getLabel() == 'Some.Movie.2020.mkv'


def test_apply_item_metadata_skips_malformed_meta_fields_without_poisoning_others(kodi_stubs, monkeypatch):
    """Malformed Stremio meta values must be tolerated field-by-field:
    an unparseable `imdbRating`/`runtime` is skipped, `releaseInfo`'s
    open-ended '2019-' shape is still parsed to a year, and none of that
    prevents the OTHER metadata (label, plot, genre) from coming
    through intact.
    """
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    item_meta = {
        'label': 'Dune',
        'meta': {
            'description': 'A desert planet',
            'imdbRating': 'n/a',
            'runtime': '?',
            'releaseInfo': '2019-',
            'genres': ['Sci-Fi'],
        },
    }
    kodi_stubs.player.play(76, _torrent_stream(fileIdx=0), 'movie', 'tt76', item_meta=item_meta)

    handle, succeeded, list_item = _resolved_one(env)
    assert (handle, succeeded) == (76, True)
    assert list_item.getLabel() == 'Dune'
    info = list_item.legacy_info
    assert info.get('plot') == 'A desert planet'
    assert info.get('year') == 2019  # tolerates the open-ended '2019-' shape
    assert 'rating' not in info  # 'n/a' is unparseable -> skipped, not raised
    assert 'duration' not in info  # '?' is unparseable -> skipped, not raised
    assert info.get('genre') == ['Sci-Fi']  # other fields unaffected


def test_apply_item_metadata_escapes_addon_markup_on_every_text_field(kodi_stubs, monkeypatch):
    """Addon-supplied text (label, filename-derived title, plot, tagline,
    genres, series name) lands on the playing ListItem, which Kodi's OSD
    and the skin render verbatim - so `[COLOR]`/`$INFO[...]` must be
    neutralised on EVERY such field, not only the label streamswindow
    already escapes (an unescaped plot evaluated `$INFO[...]` in the OSD).
    """
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    item_meta = {
        'label': '[COLOR red]Dune[/COLOR]',
        'meta': {
            'name': '$INFO[System.ProfileName]Show',
            'description': 'Plot $INFO[Player.Title] [B]bold[/B]',
            'tagline': '[CR]tag',
            'genres': ['[COLOR x]Sci-Fi[/COLOR]', '$VAR[evil]Drama'],
        },
    }
    stream = _torrent_stream(fileIdx=0, behaviorHints={'filename': '$INFO[Foo]Release.mkv'})
    kodi_stubs.player.play(80, stream, 'series', 'tt80:1:1', item_meta=item_meta)

    _handle, _succeeded, list_item = _resolved_one(env)
    info = list_item.legacy_info
    assert list_item.getLabel() == 'Dune'
    assert info['title'] == 'Dune'
    assert info['originaltitle'] == 'INFO[Foo]Release.mkv'
    assert info['plot'] == 'Plot INFO[Player.Title] bold'
    assert info['plotoutline'] == 'tag'
    assert info['tvshowtitle'] == 'INFO[System.ProfileName]Show'
    assert info['genre'] == ['Sci-Fi', 'VAR[evil]Drama']


def test_apply_item_metadata_applies_cast_from_meta_with_one_based_order(kodi_stubs, monkeypatch):
    """`item_meta['meta']['cast']` (a Stremio meta's plain actor-name
    array) must reach the playback ListItem via `compat.set_video_cast`,
    alongside the existing title/art/plot metadata - the OSD/info cast
    display Kodi's fullscreen player offers during playback, on both the
    `play()` and `play_direct()` paths (both funnel through
    `_apply_item_metadata`). The default stub build has no
    `System.BuildVersion`, so `compat.kodi_major_version()` falls back to
    19's legacy `ListItem.setCast()` path (`legacy_cast`).
    """
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    item_meta = {
        'label': 'Dune',
        'meta': {'description': 'A desert planet', 'cast': ['Timothee Chalamet', 'Zendaya']},
    }
    kodi_stubs.player.play(77, _torrent_stream(fileIdx=0), 'movie', 'tt77', item_meta=item_meta)

    _handle, _succeeded, list_item = _resolved_one(env)
    # title/art/plot still populated alongside the new cast wiring
    assert list_item.getLabel() == 'Dune'
    assert list_item.legacy_info.get('plot') == 'A desert planet'
    assert list_item.legacy_cast == [
        {'name': 'Timothee Chalamet', 'role': '', 'order': 1, 'thumbnail': ''},
        {'name': 'Zendaya', 'role': '', 'order': 2, 'thumbnail': ''},
    ]


def test_apply_item_metadata_no_cast_call_when_meta_has_no_cast(kodi_stubs, monkeypatch):
    """A `meta` dict present but with no `cast` key must never call
    `setCast()` at all - `compat.set_video_cast` is a no-op on absent
    input, but this guards the caller side too."""
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    item_meta = {'label': 'Dune', 'meta': {'description': 'A desert planet'}}
    kodi_stubs.player.play(78, _torrent_stream(fileIdx=0), 'movie', 'tt78', item_meta=item_meta)

    _handle, _succeeded, list_item = _resolved_one(env)
    assert list_item.legacy_cast is None
    assert list_item.info_tag.calls == {}


def test_apply_item_metadata_no_cast_call_when_item_meta_has_no_meta_key(kodi_stubs, monkeypatch):
    """No `item_meta['meta']` at all (or no `item_meta`) must also never
    call `setCast()`."""
    env = kodi_stubs.env
    env.addon.settings['buffer_enable'] = False
    _ServerScript(resolve_url='http://server/x/0').install(monkeypatch, kodi_stubs.player)

    kodi_stubs.player.play(79, _torrent_stream(fileIdx=0), 'movie', 'tt79', item_meta={'label': 'Dune'})

    _handle, _succeeded, list_item = _resolved_one(env)
    assert list_item.legacy_cast is None
    assert list_item.info_tag.calls == {}


# --- _fetch_subtitle_urls: subs_language filtering (issue #6) -------------
# Kodi reads an external subtitle's language from its filename, and addon
# subtitle URLs end in opaque numeric ids, so every attached track used to
# arrive with an empty language - Kodi's auto-selection then picked
# arbitrarily among a mixed-language batch. _fetch_subtitle_urls now narrows
# collect_subtitles()'s result to subs_language via filter_subtitles()
# (the real, unpatched function) before any URL reaches setSubtitles().


class _StubAddonStore:
    """No-op lib.store.Store stand-in: only get_enabled_addons() is reached, and
    only to build the (unused, since collect_subtitles is monkeypatched
    below) addon list collect_subtitles() would otherwise query."""

    def get_addons(self):
        return []

    def get_enabled_addons(self):
        return []


class _FakeSubtitleStore:
    """lib.store.Store stand-in carrying real descriptors (unlike
    _StubAddonStore above): the disabled-addon dispatch test below needs
    get_enabled_addons() to actually filter, since collect_subtitles()
    runs unpatched there."""

    def __init__(self, addons):
        self._addons = addons

    def get_addons(self):
        return self._addons

    def get_enabled_addons(self):
        return [a for a in self._addons if not (a.get('flags') or {}).get('disabled')]


class _FakeSubtitleClient:
    """Fake AddonClient.subtitles(): records every transport_url queried,
    so a test can assert a disabled addon received no request."""

    def __init__(self):
        self.calls = []

    def subtitles(self, base, rtype, sid, extra=None):
        self.calls.append(base)
        return [{'lang': 'en', 'url': '%s/sub.srt' % base}]


def _install_collect_subtitles(monkeypatch, player_module, subs):
    monkeypatch.setattr(player_module, 'collect_subtitles', lambda *a, **k: subs)
    monkeypatch.setattr(player_module, 'get_client', lambda: None)
    monkeypatch.setattr(player_module, 'get_store', lambda: _StubAddonStore())


def test_fetch_subtitle_urls_filters_to_preferred_language_in_collect_order(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    env.addon.settings['subs_enable'] = True
    env.addon.settings['subs_language'] = 'en'
    subs = [
        {'lang': 'es', 'url': 'https://x/es.srt'},
        {'lang': 'en', 'url': 'https://x/en1.srt'},
        {'lang': 'fr', 'url': 'https://x/fr.srt'},
        {'lang': 'en', 'url': 'https://x/en2.srt'},
    ]
    _install_collect_subtitles(monkeypatch, kodi_stubs.player, subs)

    urls = kodi_stubs.player._fetch_subtitle_urls({}, 'movie', 'tt1')

    assert urls == ['https://x/en1.srt', 'https://x/en2.srt']


def test_fetch_subtitle_urls_no_matching_language_returns_nothing(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    env.addon.settings['subs_enable'] = True
    env.addon.settings['subs_language'] = 'en'
    subs = [{'lang': 'es', 'url': 'https://x/es.srt'}, {'lang': 'fr', 'url': 'https://x/fr.srt'}]
    _install_collect_subtitles(monkeypatch, kodi_stubs.player, subs)

    assert kodi_stubs.player._fetch_subtitle_urls({}, 'movie', 'tt1') == []


def test_fetch_subtitle_urls_more_than_twenty_matches_keeps_only_first_twenty(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    env.addon.settings['subs_enable'] = True
    env.addon.settings['subs_language'] = 'en'
    subs = [{'lang': 'en', 'url': 'https://x/%d.srt' % i} for i in range(25)]
    _install_collect_subtitles(monkeypatch, kodi_stubs.player, subs)

    urls = kodi_stubs.player._fetch_subtitle_urls({}, 'movie', 'tt1')

    assert urls == ['https://x/%d.srt' % i for i in range(20)]


def test_subtitle_fetch_disabled_setting_skips_collect_subtitles_entirely(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    env.addon.settings['subs_enable'] = False
    calls = []
    monkeypatch.setattr(kodi_stubs.player, 'collect_subtitles', lambda *a, **k: calls.append(1) or [])

    assert kodi_stubs.player._SubtitleFetch.start({}, 'movie', 'tt1') is None
    assert calls == []


def test_fetch_subtitle_urls_never_dispatches_to_a_disabled_addon(kodi_stubs, monkeypatch):
    """collect_subtitles() must fan out through get_enabled_addons(), not
    get_addons(): a disabled subtitle-capable addon must receive no
    request, even though it would otherwise return a match."""
    env = kodi_stubs.env
    env.addon.settings['subs_enable'] = True
    env.addon.settings['subs_language'] = 'en'
    manifest = {'resources': ['subtitles'], 'types': ['movie']}
    client = _FakeSubtitleClient()
    store = _FakeSubtitleStore([
        {'transportUrl': 'https://enabled.example/manifest.json', 'manifest': manifest},
        {'transportUrl': 'https://disabled.example/manifest.json', 'manifest': manifest,
         'flags': {'disabled': True}},
    ])
    monkeypatch.setattr(kodi_stubs.player, 'get_client', lambda: client)
    monkeypatch.setattr(kodi_stubs.player, 'get_store', lambda: store)

    urls = kodi_stubs.player._fetch_subtitle_urls({}, 'movie', 'tt1')

    assert client.calls == ['https://enabled.example/manifest.json']
    assert urls == ['https://enabled.example/manifest.json/sub.srt']


# --- addon subtitles during resolve: looked up alongside stream preparation
# --- and awaited (bounded) while the "Preparing stream" dialog is still up.
# --- kodi.log: the lookup used to run AFTER the dialog closed, a cold
# --- OpenSubtitles took 30s, and picks made on the idle-looking stream list
# --- meanwhile were replayed once playback had started.


class _ScriptedSubtitleFetch:
    """Synchronous stand-in for lib.ui.player._SubtitleFetch: `done()`
    turns True after `done_after` calls (never, when None)."""

    def __init__(self, urls=None, done_after=0):
        self.urls = None
        self._final_urls = urls
        self._done_after = done_after
        self.done_calls = 0

    def done(self):
        self.done_calls += 1
        finished = self._done_after is not None and self.done_calls > self._done_after
        if finished:
            self.urls = self._final_urls
        return finished


def _install_subtitle_fetch(monkeypatch, player_module, fetch, order=None):
    def start(behavior_hints, stype, sid):
        if order is not None:
            order.append('subtitles')
        return fetch

    monkeypatch.setattr(player_module._SubtitleFetch, 'start', staticmethod(start))


def test_subtitle_fetch_runs_on_a_background_thread_and_exposes_its_urls(kodi_stubs, monkeypatch):
    import threading

    kodi_stubs.env.addon.settings['subs_enable'] = True
    caller = threading.current_thread()
    ran_on = []

    def fetch_urls(behavior_hints, stype, sid):
        ran_on.append(threading.current_thread())
        return ['https://x/%s.srt' % sid]

    monkeypatch.setattr(kodi_stubs.player, '_fetch_subtitle_urls', fetch_urls)

    fetch = kodi_stubs.player._SubtitleFetch.start({}, 'movie', 'tt90')

    assert fetch._done.wait(5)
    assert fetch.done() is True
    assert fetch.urls == ['https://x/tt90.srt']
    assert ran_on and ran_on[0] is not caller


def test_subtitle_fetch_is_not_started_when_addon_subtitles_are_off(kodi_stubs, monkeypatch):
    kodi_stubs.env.addon.settings['subs_enable'] = False
    calls = []
    monkeypatch.setattr(kodi_stubs.player, '_fetch_subtitle_urls', lambda *a: calls.append(a) or [])

    assert kodi_stubs.player._SubtitleFetch.start({}, 'movie', 'tt91') is None
    assert calls == []


def test_resolve_starts_the_subtitle_lookup_before_the_torrent_prebuffer(kodi_stubs, monkeypatch):
    order = []
    _ServerScript(resolve_url='http://127.0.0.1:11470/%s/0' % INFO_HASH).install(monkeypatch, kodi_stubs.player)
    _install_subtitle_fetch(monkeypatch, kodi_stubs.player, _ScriptedSubtitleFetch(['https://x/en.srt']), order)

    def fake_prebuffer(server, stream, url, dialog, monitor, item_meta=None, resume=None):
        order.append('prebuffer')
        return True, url, None

    monkeypatch.setattr(kodi_stubs.player, '_prebuffer_torrent', fake_prebuffer)

    assert kodi_stubs.player.play_direct({'infoHash': INFO_HASH, 'fileIdx': 0}, 'movie', 'tt92') is True

    assert order == ['subtitles', 'prebuffer']
    _url, list_item = kodi_stubs.env.player_play_calls[0]
    assert list_item.subtitles == ['https://x/en.srt']


def test_resolve_waits_for_late_subtitles_under_the_dialog_then_attaches_them(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)
    fetch = _ScriptedSubtitleFetch(['https://x/late.srt'], done_after=3)
    _install_subtitle_fetch(monkeypatch, kodi_stubs.player, fetch)
    closed_before_play = []
    monkeypatch.setattr(
        kodi_stubs.player, '_record_now_playing',
        lambda *a: closed_before_play.append(env.dialog_closed_count),
    )

    assert kodi_stubs.player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt93') is True

    subtitle_updates = [u for u in env.dialog_updates if u[1] == kodi_stubs.player.L(30390)]
    assert subtitle_updates and subtitle_updates[0][0] == kodi_stubs.player._SUBTITLE_PERCENT
    assert closed_before_play == [1]  # the dialog was closed only after the wait
    _url, list_item = env.player_play_calls[0]
    assert list_item.subtitles == ['https://x/late.srt']


class _SessionServer:
    def __init__(self):
        self.removed = []
        self.stats = []

    def remove_engine(self, info_hash, timeout=None):
        self.removed.append(info_hash)

    def torrent_stats(self, info_hash, file_idx=None, timeout=None):
        self.stats.append((info_hash, file_idx, timeout))
        return True


class _SessionPin:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


def test_cancel_after_prebuffer_ends_the_torrent_session(kodi_stubs, monkeypatch):
    """The pin and the engine's torrent used to outlive a Back pressed during the
    subtitle wait: no playback watcher exists yet to end the session."""
    player = kodi_stubs.player
    _ServerScript(resolve_url='http://127.0.0.1:11470/%s/0' % INFO_HASH).install(monkeypatch, player)
    server, pin = _SessionServer(), _SessionPin()

    def fake_prebuffer(_server, stream, url, dialog, monitor, item_meta=None, resume=None):
        player._register_session(server, INFO_HASH, pin)
        return True, url, None

    monkeypatch.setattr(player, '_prebuffer_torrent', fake_prebuffer)
    monkeypatch.setattr(player, '_await_subtitles', lambda *a, **k: False)

    assert player.play_direct({'infoHash': INFO_HASH, 'fileIdx': 0}, 'movie', 'tt95') is False

    assert pin.stopped
    assert server.removed == [INFO_HASH]
    assert player._current_pin() is None


def test_a_failed_pick_does_not_end_the_session_of_a_video_still_playing(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    _ServerScript(resolve_url=None).install(monkeypatch, player)
    server, pin = _SessionServer(), _SessionPin()
    player._register_session(server, 'a' * 40, pin)

    assert player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt96') is False

    assert not pin.stopped
    assert server.removed == []


def test_registering_a_new_torrent_ends_the_superseded_one(kodi_stubs):
    player = kodi_stubs.player
    server, old_pin, new_pin = _SessionServer(), _SessionPin(), _SessionPin()
    player._register_session(server, 'a' * 40, old_pin)

    player._register_session(server, 'b' * 40, new_pin)

    assert old_pin.stopped and not new_pin.stopped
    assert server.removed == ['a' * 40]


def test_re_registering_the_same_torrent_keeps_its_engine(kodi_stubs):
    """A re-pick of the same torrent must not delete what it just pre-buffered."""
    player = kodi_stubs.player
    server, old_pin, new_pin = _SessionServer(), _SessionPin(), _SessionPin()
    player._register_session(server, INFO_HASH, old_pin)

    player._register_session(server, INFO_HASH, new_pin)

    assert old_pin.stopped
    assert server.removed == []


def test_a_superseded_watcher_cannot_end_the_newer_session(kodi_stubs):
    player = kodi_stubs.player
    server, old_pin, new_pin = _SessionServer(), _SessionPin(), _SessionPin()
    player._register_session(server, 'a' * 40, old_pin)
    player._register_session(server, 'b' * 40, new_pin)

    player._end_session_if(old_pin)

    assert not new_pin.stopped
    assert player._current_pin() is new_pin


def test_resolve_asks_to_resume_before_the_dialog_and_prebuffer(kodi_stubs, monkeypatch):
    """The keep-alive pin's clock starts at pre-buffer; a prompt shown after it
    ran the pin out while the user was still reading."""
    player = kodi_stubs.player
    order = []
    _ServerScript(resolve_url='http://127.0.0.1:11470/%s/0' % INFO_HASH).install(monkeypatch, player)
    monkeypatch.setattr(player, '_ask_resume_point', lambda *a: order.append('resume') or (5000, 600000))
    monkeypatch.setattr(player, '_record_now_playing', lambda *a: order.append(('record', a[-1])))

    def fake_prebuffer(server, stream, url, dialog, monitor, item_meta=None, resume=None):
        order.append('prebuffer')
        return True, url, None

    monkeypatch.setattr(player, '_prebuffer_torrent', fake_prebuffer)

    assert player.play_direct({'infoHash': INFO_HASH, 'fileIdx': 0}, 'movie', 'tt97') is True

    assert order == ['resume', 'prebuffer', ('record', 5000)]


def test_resolve_gives_up_on_subtitles_after_the_grace_and_still_plays(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)
    _install_subtitle_fetch(monkeypatch, kodi_stubs.player, _ScriptedSubtitleFetch(done_after=None))

    assert kodi_stubs.player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt94') is True

    grace = kodi_stubs.player._SUBTITLE_GRACE_SECONDS
    poll = kodi_stubs.player._SUBTITLE_POLL_SECONDS
    waited = sum(t for t in env.wait_calls if t == poll)
    assert grace <= waited < grace + 2 * poll
    _url, list_item = env.player_play_calls[0]
    assert list_item.subtitles is None
    assert any('starting without them' in msg for msg, _level in env.log_calls)


def test_resolve_cancelled_while_waiting_for_subtitles_never_plays(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)
    _install_subtitle_fetch(monkeypatch, kodi_stubs.player, _ScriptedSubtitleFetch(done_after=None))
    # Not cancelled through resolve; cancelled once the subtitle wait is showing.
    env.cancel = lambda: any(u[1] == kodi_stubs.player.L(30390) for u in env.dialog_updates)

    assert kodi_stubs.player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt95') is False

    assert env.player_play_calls == []
    assert env.dialog_closed_count == 1


# --- play_direct(on_ready=...): fires immediately before xbmc.Player().play(),
# --- only on successful resolution, and never blocks playback on its own -


def test_play_direct_on_ready_invoked_once_immediately_before_player_play(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)

    calls = []

    def on_ready():
        calls.append(len(env.player_play_calls))  # must run BEFORE Player().play() is recorded

    result = kodi_stubs.player.play_direct(
        {'url': 'https://example.com/a.mp4'}, 'movie', 'tt73', on_ready=on_ready,
    )

    assert result is True
    assert calls == [0]  # exactly one call, and it ran before any play() was recorded
    assert len(env.player_play_calls) == 1


def test_play_direct_on_ready_not_called_when_resolution_fails(kodi_stubs, monkeypatch):
    env = kodi_stubs.env
    _ServerScript(resolve_url=None).install(monkeypatch, kodi_stubs.player)
    calls = []

    result = kodi_stubs.player.play_direct(
        {'url': 'https://example.com/a.mp4'}, 'movie', 'tt74', on_ready=lambda: calls.append(1),
    )

    assert result is False
    assert calls == []
    assert env.player_play_calls == []


def test_play_direct_on_ready_exception_is_logged_and_swallowed_but_playback_still_starts(kodi_stubs, monkeypatch):
    """A broken `on_ready` hook must never prevent playback that has
    already been resolved - it is logged at LOGWARNING and swallowed,
    and `xbmc.Player().play()` still runs.
    """
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, kodi_stubs.player)

    def boom():
        raise RuntimeError('hook boom')

    result = kodi_stubs.player.play_direct(
        {'url': 'https://example.com/a.mp4'}, 'movie', 'tt75', on_ready=boom,
    )

    assert result is True
    assert len(env.player_play_calls) == 1
    assert any(level == kodi_stubs.player.xbmc.LOGWARNING for _, level in env.log_calls)


@contextlib.contextmanager
def _kodi_stubs_with_yesno(yesno_answers):
    """Like the `kodi_stubs` fixture above, but with scripted
    `dialogs.confirm()` answers queued up front -- that fixture has no
    such parameter (no other test in this file needs one)."""
    with install_kodi_stubs(reload=_RELOADED_MODULES, localized={30090: 'attempt %d of %d'}) as ctx:
        yield _wire_player_dialogs(ctx, yesno_answers)




# --- lib.ui.playbackmeta: pure filename/MIME helpers, tested directly ------
# (no kodi_stubs needed - playbackmeta.py has no xbmc dependency)


def test_mime_for_known_extension_returns_mimetype():
    assert playbackmeta.mime_for('Movie.2020.mkv') == 'video/x-matroska'


def test_mime_for_unknown_or_absent_extension_returns_none():
    assert playbackmeta.mime_for('Movie.2020.xyz') is None
    assert playbackmeta.mime_for('') is None
    assert playbackmeta.mime_for(None) is None


def test_filename_from_url_strips_headers_and_query_string():
    url = 'http://server/x/0/Movie.mkv?token=1|User-Agent=test'
    assert playbackmeta.filename_from_url(url) == 'Movie.mkv'


def test_is_adaptive_stream_prefers_bridge_hint_over_url_extension():
    """The bridge's own `behaviorHints.rivuletManifestType` hint wins even
    when the resolved url's own extension would say something else (or
    nothing at all) - it already ran Stream4Me's own is_adaptive_entry()
    check against the source entry, before this url even existed."""
    hints = {'rivuletManifestType': 'mpd'}
    assert playbackmeta.is_adaptive_stream(hints, 'https://cdn.example/plain.mp4') == 'mpd'


def test_is_adaptive_stream_falls_back_to_url_extension():
    assert playbackmeta.is_adaptive_stream({}, 'https://cdn.example/index.m3u8') == 'hls'
    assert playbackmeta.is_adaptive_stream({}, 'https://cdn.example/manifest.mpd') == 'mpd'


def test_is_adaptive_stream_extension_check_ignores_headers_and_query_suffix():
    url = 'https://cdn.example/index.m3u8?token=1|User-Agent=test'
    assert playbackmeta.is_adaptive_stream({}, url) == 'hls'


def test_is_adaptive_stream_unknown_extension_or_hint_returns_none():
    assert playbackmeta.is_adaptive_stream({}, 'https://cdn.example/movie.mkv') is None
    assert playbackmeta.is_adaptive_stream({'rivuletManifestType': 'bogus'}, 'https://x/a.mkv') is None
    assert playbackmeta.is_adaptive_stream(None, '') is None
    assert playbackmeta.is_adaptive_stream(None, None) is None


def test_extract_file_name_returns_name_at_index():
    stats = {'files': [{'name': 'a.mkv'}, {'name': 'b.mkv'}]}
    assert playbackmeta.extract_file_name(stats, 1) == 'b.mkv'


def test_extract_file_name_out_of_range_or_malformed_returns_none():
    assert playbackmeta.extract_file_name({'files': [{'name': 'a.mkv'}]}, 5) is None
    assert playbackmeta.extract_file_name({'files': 'not-a-list'}, 0) is None
    assert playbackmeta.extract_file_name({}, 0) is None
    assert playbackmeta.extract_file_name(None, 0) is None


# --- session lifetime: engine keep-alive polls, grace hold, pre-buffer claim ----


class _InlineThread:
    """`threading.Thread` stand-in that runs its target inside `start()`, so
    `_watch_playback_end()`'s watcher can be driven deterministically."""

    def __init__(self, target=None, name=None, daemon=None):
        self._target = target

    def start(self):
        self._target()


def _watch(player, monkeypatch, pin):
    monkeypatch.setattr(player.threading, 'Thread', _InlineThread)
    player._watch_playback_end(pin)


def _claimed(player, info_hash=INFO_HASH):
    return info_hash in player._prebuffering


class _IndexedPin(_SessionPin):
    file_idx = 2


def test_release_keeps_the_engine_while_the_same_torrent_is_being_prebuffered(kodi_stubs, monkeypatch):
    """A re-pick's pre-buffer registers its session only when it ENDS; the old
    session's release in between used to remove the engine under it."""
    player = kodi_stubs.player
    server, old_pin = _SessionServer(), _SessionPin()
    player._register_session(server, INFO_HASH, old_pin)
    script = _ServerScript(
        create_engine_result={'files': [{'length': 50 * 1024 * 1024}]},
        iter_front_attempts=[[DEFAULT_TARGET_BYTES]],
    ).install(monkeypatch, player)
    ended_during = []
    monkeypatch.setattr(
        player, '_poll_stats_best_effort',
        lambda *a, **k: ended_during.append((player._end_session_if(old_pin), _claimed(player))),
    )

    proceed, _url, _name = player._prebuffer_torrent(
        script.build_class()('http://server'), _torrent_stream(fileIdx=0), 'http://server/x/0',
        player.RivuletProgress(), _NullMonitor(),
    )

    assert proceed is True
    assert ended_during == [(None, True)]
    assert old_pin.stopped  # the pin always stops...
    assert server.removed == []  # ...but the engine stays
    assert _claimed(player) is False  # claim released with the pre-buffer


def test_the_prebuffer_claim_is_released_when_it_fails_or_is_cancelled(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    script = _ServerScript(create_engine_result={}).install(monkeypatch, player)
    kodi_stubs.env.cancel = True

    proceed, _url, _name = player._prebuffer_torrent(
        script.build_class()('http://server'), _torrent_stream(fileIdx=0), 'http://server/x/0',
        player.RivuletProgress(), _NullMonitor(),
    )

    assert proceed is False
    assert _claimed(player) is False


def test_the_prebuffer_claim_is_released_when_the_front_cannot_be_read(kodi_stubs, monkeypatch):
    """Not cancelled and not an exception: the budget runs out below the header
    floor (`_FILL_EMPTY`), the pre-buffer fails, and the claim must still go."""
    from lib.stremio.server import ServerError

    player = kodi_stubs.player
    script = _ServerScript(
        create_engine_result={}, iter_front_attempts=[ServerError('GET failed: ReadTimeout')],
    ).install(monkeypatch, player)

    proceed, _url, _name = player._prebuffer_torrent(
        script.build_class()('http://server'), _torrent_stream(fileIdx=0), 'http://server/x/0',
        player.RivuletProgress(), _NullMonitor(),
    )

    assert proceed is False
    assert len(script.iter_front_calls) == player._MAX_FRONT_ATTEMPTS  # the whole budget was spent
    assert _claimed(player) is False


def test_release_removes_the_engine_again_once_the_prebuffer_is_gone(kodi_stubs):
    player = kodi_stubs.player
    server, pin = _SessionServer(), _SessionPin()
    player._register_session(server, INFO_HASH, pin)
    player._claim_prebuffer(INFO_HASH)
    player._claim_prebuffer(INFO_HASH)
    player._unclaim_prebuffer(INFO_HASH)
    assert _claimed(player)  # two overlapping pre-buffers: one is still running
    player._unclaim_prebuffer(INFO_HASH)

    player._end_session_if(pin)

    assert server.removed == [INFO_HASH]


def test_the_watcher_polls_the_engine_every_minute_while_playing_then_holds_the_session_before_release(
    kodi_stubs, monkeypatch,
):
    player = kodi_stubs.player
    env = kodi_stubs.env
    server, pin = _SessionServer(), _IndexedPin()
    player._register_session(server, INFO_HASH, pin)
    env.player_is_playing = lambda n: n <= 130  # a 130 s video, pauses included

    _watch(player, monkeypatch, pin)

    assert server.stats == [(INFO_HASH, 2, player._ENGINE_STATS_TIMEOUT)] * 2  # at 60 s and 120 s
    assert len(env.wait_calls) == 130 + int(player._SESSION_GRACE_SECONDS)
    assert server.removed == [INFO_HASH]  # released only after the grace
    assert pin.stopped
    assert player._current_pin() is None


def test_a_session_superseded_during_the_grace_is_left_to_its_successor(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    env = kodi_stubs.env
    server, old_pin, new_pin = _SessionServer(), _SessionPin(), _SessionPin()
    player._register_session(server, INFO_HASH, old_pin)
    env.player_is_playing = lambda n: n <= 3
    env.player_is_playing_calls = 0

    def stall_replay(call_number):
        if call_number == 10:  # 7 s after playback stopped: the replay's pre-buffer registered
            player._register_session(server, INFO_HASH, new_pin)
        return False

    env.monitor_abort = stall_replay

    _watch(player, monkeypatch, old_pin)

    assert server.removed == []  # the replayed torrent keeps what it downloaded
    assert not new_pin.stopped
    assert player._current_pin() is new_pin
    assert len(env.wait_calls) == 10  # the watcher returned at once, not after the whole grace


def test_a_kodi_shutdown_during_the_grace_releases_the_session_at_once(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    env = kodi_stubs.env
    server, pin = _SessionServer(), _SessionPin()
    player._register_session(server, INFO_HASH, pin)
    env.player_is_playing = lambda n: n <= 3
    env.monitor_abort = lambda n: n >= 6

    _watch(player, monkeypatch, pin)

    assert server.removed == [INFO_HASH]
    assert len(env.wait_calls) == 6


def test_a_session_whose_playback_never_started_is_released_without_the_grace(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    env = kodi_stubs.env
    server, pin = _SessionServer(), _SessionPin()
    player._register_session(server, INFO_HASH, pin)
    env.player_is_playing = False

    _watch(player, monkeypatch, pin)

    assert server.removed == [INFO_HASH]
    assert len(env.wait_calls) == int(player._PLAYBACK_START_WAIT_SECONDS)
    assert server.stats == []


def test_resolve_with_a_resume_point_skips_the_prompt_and_threads_it_to_the_prebuffer(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    env = kodi_stubs.env
    _ServerScript(resolve_url='http://127.0.0.1:11470/%s/0' % INFO_HASH).install(monkeypatch, player)
    recorded = []
    seen = []
    accepted = []
    monkeypatch.setattr(player, '_record_now_playing', lambda *a: recorded.append(a[-1]))

    def no_lookup(*_args):
        raise AssertionError('the stored progress was looked up although the caller chose the resume point')

    monkeypatch.setattr(player, '_ask_resume_point', no_lookup)

    def fake_prebuffer(server, stream, url, dialog, monitor, item_meta=None, resume=None):
        seen.append(resume)
        return True, url, None

    monkeypatch.setattr(player, '_prebuffer_torrent', fake_prebuffer)

    played = player.play_direct(
        {'infoHash': INFO_HASH, 'fileIdx': 0}, 'movie', 'tt98', resume=(2_651_400, 7_200_000),
        on_resume=accepted.append,
    )

    assert played is True
    assert env.dialog_yesno_prompts == []  # no resume prompt
    assert accepted == [(2_651_400, 7_200_000)]
    assert seen == [(2_651_400, 7_200_000)]
    assert recorded == [2_651_400]  # the service's onAVStarted seeks there


def test_a_resume_point_chosen_in_the_prompt_reaches_the_prebuffer_with_its_duration(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    _ServerScript(resolve_url='http://127.0.0.1:11470/%s/0' % INFO_HASH).install(monkeypatch, player)
    seen = []
    monkeypatch.setattr(player, 'confirm', lambda *a: True)
    monkeypatch.setattr(player, '_record_now_playing', lambda *a: None)

    class _Store:
        def get_progress(self, stype, sid, video_id):
            return {'position_ms': 2_656_000, 'duration_ms': 7_200_000}

    monkeypatch.setattr(player, 'get_store', lambda: _Store())

    def fake_prebuffer(server, stream, url, dialog, monitor, item_meta=None, resume=None):
        seen.append(resume)
        return True, url, None

    monkeypatch.setattr(player, '_prebuffer_torrent', fake_prebuffer)

    assert player.play_direct({'infoHash': INFO_HASH, 'fileIdx': 0}, 'movie', 'tt99') is True

    assert seen == [(2_656_000, 7_200_000)]


def test_the_resume_point_play_direct_starts_at_is_reported_to_on_resume(kodi_stubs, monkeypatch):
    """What the viewer answered, not what is stored: accepted -> the pair,
    declined (Start Over) -> None, with the stored progress untouched."""
    player = kodi_stubs.player
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, player)
    monkeypatch.setattr(player, '_record_now_playing', lambda *a: None)

    class _Store:
        def get_progress(self, stype, sid, video_id):
            return {'position_ms': 1_800_000, 'duration_ms': 3_600_000}

    monkeypatch.setattr(player, 'get_store', lambda: _Store())
    reported = []
    answers = iter([True, False])
    monkeypatch.setattr(player, 'confirm', lambda *a: next(answers))

    assert player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt1', on_resume=reported.append)
    assert player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt1', on_resume=reported.append)

    assert reported == [(1_800_000, 3_600_000), None]


def test_a_stream_with_an_unusable_info_hash_keeps_its_resolved_url_and_claims_nothing(kodi_stubs, monkeypatch):
    """A stream carrying a direct URL AND a list `infoHash` resolves to the URL; the
    pre-buffer must neither raise (an unhashable claim key) nor touch the engine."""
    player = kodi_stubs.player
    env = kodi_stubs.env
    script = _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, player)

    played = player.play_direct(
        {'url': 'https://example.com/a.mp4', 'infoHash': [INFO_HASH]}, 'movie', 'tt1',
    )

    assert played is True
    assert env.player_play_calls[0][0] == 'https://example.com/a.mp4'
    assert script.create_engine_calls == [] and script.iter_front_calls == []
    assert player._prebuffering == {}


def test_a_claim_waits_for_a_removal_of_its_torrent_that_is_already_on_the_wire(kodi_stubs):
    """The removal's claim check and its request are two steps: a pre-buffer
    claiming in between must not be followed by the request."""
    import threading

    player = kodi_stubs.player
    order = []
    removing, finish = threading.Event(), threading.Event()

    class _SlowServer:
        def remove_engine(self, info_hash, timeout=None):
            removing.set()
            finish.wait(5)
            order.append('removed')

    old_pin = _SessionPin()
    player._register_session(_SlowServer(), INFO_HASH, old_pin)
    ender = threading.Thread(target=player._end_session_if, args=(old_pin,))
    ender.start()
    assert removing.wait(5)

    def claim():
        player._claim_prebuffer(INFO_HASH)
        order.append('claimed')

    claimer = threading.Thread(target=claim)
    claimer.start()
    claimer.join(0.3)
    assert claimer.is_alive()  # parked behind the removal
    assert not _claimed(player)

    finish.set()
    ender.join(5)
    claimer.join(5)

    assert order == ['removed', 'claimed']
    assert _claimed(player)
    assert player._removing == {}


def test_a_claim_of_another_torrent_does_not_wait_for_a_removal(kodi_stubs):
    import threading

    player = kodi_stubs.player
    removing, finish = threading.Event(), threading.Event()

    class _SlowServer:
        def remove_engine(self, info_hash, timeout=None):
            removing.set()
            finish.wait(5)

    old_pin = _SessionPin()
    player._register_session(_SlowServer(), INFO_HASH, old_pin)
    ender = threading.Thread(target=player._end_session_if, args=(old_pin,))
    ender.start()
    try:
        assert removing.wait(5)
        player._claim_prebuffer('f' * 40)  # returns at once
        assert 'f' * 40 in player._prebuffering
    finally:
        finish.set()
        ender.join(5)


def test_a_direct_stream_starts_no_watcher_and_leaves_the_previous_sessions_grace_alone(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, player)
    old_pin = _SessionPin()
    player._register_session(_SessionServer(), INFO_HASH, old_pin)  # a torrent still in its grace
    watched = []
    monkeypatch.setattr(player, '_watch_playback_end', watched.append)

    assert player.play_direct({'url': 'https://example.com/a.mp4'}, 'movie', 'tt1') is True
    player.play(7, {'url': 'https://example.com/a.mp4'}, 'movie', 'tt1')

    assert watched == [None, None]
    assert player._current_pin() is old_pin


def test_a_torrent_handoff_watches_the_pin_it_registered(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    _ServerScript(resolve_url='http://127.0.0.1:11470/%s/0' % INFO_HASH).install(monkeypatch, player)
    old_pin, new_pin = _SessionPin(), _SessionPin()
    server = _SessionServer()
    player._register_session(server, 'a' * 40, old_pin)

    def fake_prebuffer(_server, stream, url, dialog, monitor, item_meta=None, resume=None):
        player._register_session(server, INFO_HASH, new_pin)
        return True, url, None

    monkeypatch.setattr(player, '_prebuffer_torrent', fake_prebuffer)
    watched = []
    monkeypatch.setattr(player, '_watch_playback_end', watched.append)

    assert player.play_direct({'infoHash': INFO_HASH, 'fileIdx': 0}, 'movie', 'tt1') is True

    assert watched == [new_pin]


def test_a_watcher_for_no_pin_is_never_started(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    started = []

    class _Thread:
        def __init__(self, *a, **k):
            started.append(1)

        def start(self):
            started.append(2)

    monkeypatch.setattr(player.threading, 'Thread', _Thread)

    player._watch_playback_end(None)

    assert started == []


def test_a_cancelled_stats_wait_is_reported_as_cancelled_not_as_missing_stats(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    monkeypatch.setattr(player, 'wait_cancellable', lambda *a, **k: player.CANCELLED)

    class _Dialog:
        def iscanceled(self):
            return False

    assert player._poll_stats_best_effort(_SessionServer(), INFO_HASH, None, _Dialog()) is player.CANCELLED


def test_a_shutdown_during_the_stats_wait_stops_the_fill_before_any_read(kodi_stubs, monkeypatch):
    """`wait_cancellable()` reports a Kodi shutdown without marking the dialog
    cancelled: the fill used to read that as "no stats" and start a Range request."""
    player = kodi_stubs.player
    script = _ServerScript(
        create_engine_result={'files': [{'length': 50 * 1024 * 1024}]}, iter_front_attempts=[[DEFAULT_TARGET_BYTES]],
    ).install(monkeypatch, player)
    monkeypatch.setattr(player, '_poll_stats_best_effort', lambda *a, **k: player.CANCELLED)

    proceed, _url, _name = player._prebuffer_torrent(
        script.build_class()('http://server'), _torrent_stream(fileIdx=0), 'http://server/x/0',
        player.RivuletProgress(), _NullMonitor(),
    )

    assert proceed is False
    assert script.iter_front_calls == []
    assert _claimed(player) is False


# --- review fixes: url+infoHash, resume Back, malformed fields, fileIdx ----


def test_a_url_stream_that_also_carries_an_info_hash_needs_no_engine(kodi_stubs, monkeypatch):
    """`resolve_stream()` plays the url, so neither the server wait nor the
    swarm pre-buffer may run: an engine that is down must not block it."""
    player = kodi_stubs.player
    env = kodi_stubs.env
    script = _ServerScript(available=False, resolve_url='https://example.com/a.mp4').install(monkeypatch, player)

    assert player.play_direct({'url': 'https://example.com/a.mp4', 'infoHash': INFO_HASH}, 'movie', 'tt1') is True

    assert env.player_play_calls[0][0] == 'https://example.com/a.mp4'
    assert script.is_available_calls == 0
    assert script.create_engine_calls == [] and script.iter_front_calls == []


def test_back_on_the_resume_prompt_cancels_playback_and_keeps_the_saved_position(kodi_stubs, monkeypatch):
    """Back is not "Start from beginning": nothing plays and no now-playing
    context (whose resume offset the service would then save from 0) is written."""
    player = kodi_stubs.player
    env = kodi_stubs.env
    _ServerScript(resolve_url='https://example.com/a.mp4').install(monkeypatch, player)
    recorded = []
    monkeypatch.setattr(player, '_record_now_playing', lambda *a: recorded.append(a))

    class _Store:
        def get_progress(self, stype, sid, video_id):
            return {'position_ms': 1_800_000, 'duration_ms': 3_600_000}

    monkeypatch.setattr(player, 'get_store', lambda: _Store())
    monkeypatch.setattr(player, 'confirm', lambda *a: None)
    reported = []

    assert player.play_direct(
        {'url': 'https://example.com/a.mp4'}, 'movie', 'tt1', on_resume=reported.append,
    ) is False

    assert env.player_play_calls == []
    assert recorded == [] and reported == []


@pytest.mark.parametrize('stream', [
    {'url': 'https://example.com/a.mp4', 'behaviorHints': 'nope'},
    {'url': 'https://example.com/a.mp4', 'behaviorHints': ['x']},
    {'url': 'https://example.com/a.mp4', 'behaviorHints': {'proxyHeaders': ['x']}},
    {'url': 'https://example.com/a.mp4', 'behaviorHints': {'proxyHeaders': {'request': ['x']}}},
    {'url': 'https://example.com/a.mp4', 'behaviorHints': {'filename': 7}, 'title': 5, 'name': ['n']},
    {'url': 'https://example.com/a.m3u8', 'behaviorHints': {'rivuletDrm': {'type': 'w', 'license': 3}}},
])
def test_malformed_addon_stream_fields_do_not_stop_playback(kodi_stubs, monkeypatch, stream):
    player = kodi_stubs.player
    _ServerScript(resolve_url=stream['url']).install(monkeypatch, player)

    assert player.play_direct(stream, 'movie', 'tt1') is True


def test_a_string_file_idx_is_unknown_to_the_prebuffer_like_it_is_to_the_play_url(kodi_stubs, monkeypatch):
    player = kodi_stubs.player
    script = _ServerScript(resolve_url='http://server/x/-1').install(monkeypatch, player)
    asked = []

    def fake_await(server, stream, info_hash, url, dialog, monitor):
        asked.append(True)
        return player.UNKNOWN_FILE_IDX, url, True, None

    monkeypatch.setattr(player, '_await_file_idx', fake_await)

    proceed, _url, _name = player._prebuffer_torrent(
        script.build_class()('http://server'), _torrent_stream(fileIdx='2'), 'http://server/x/-1',
        player.RivuletProgress(), _NullMonitor(),
    )

    assert proceed is True and asked == [True]
