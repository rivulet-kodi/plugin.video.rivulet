# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Shared pytest fixtures for the pure-Python (non-xbmc) layer.

No test in this suite may touch the network. Every HTTP-capable module under
test (``lib.stremio.addons``, ``lib.stremio.server``, ``lib.stremio.api``)
either binds ``requests`` at module scope or lazily does ``import requests``
inside a method - either way it ends up looking up attributes on the single
``requests`` module object cached in ``sys.modules``. Patching that object's
``get``/``post``/``Session`` directly (rather than patching each
module-under-test's own namespace) therefore works uniformly regardless of
which import style a given module uses.
"""
import contextlib
import json
import os
import socket
import sys
import threading
from pathlib import Path

import pytest
import requests
from hypothesis import HealthCheck, settings

# --- sys.path bootstrap ----------------------------------------------------
# tests/ lives at the repo root alongside lib/, default.py, service.py.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# kodistubs imports `lib.ui` submodules by dotted name at call time (not
# import time), but needs REPO_ROOT on sys.path first to be importable
# itself as `tests.kodistubs` - hence this import follows the bootstrap.
from tests.kodistubs import install_kodi_stubs

# --- Hypothesis profiles -------------------------------------------------------
# The property tests (tests/test_fuzz_*.py) are regression tests, not a
# search: a CI run must give the same verdict for the same commit, so the
# default profile is derandomized (the example sequence is a pure function of
# the test) and keeps no example database (nothing written next to the
# checkout, nothing carried between runs). That also makes it independent of
# pytest-randomly, which reseeds `random` before every test but cannot move a
# derandomized Hypothesis run. `deadline=None`: the first example of a
# recursive strategy pays import/compilation cost, and a wall-clock deadline
# turns a loaded CI runner into a spurious failure. `too_slow` is suppressed
# for the same reason - it measures data generation time, not the code under
# test. 75 examples per property keeps the whole fuzz suite to a few seconds.
#
# `HYPOTHESIS_PROFILE=deep pytest tests/test_fuzz_*.py` is the hunting mode:
# the same properties with thousands of fresh examples. A crash it finds is added to
# the property as an `@example` before the fix, so the default profile keeps
# replaying it.
settings.register_profile(
    "rivulet",
    max_examples=75,
    derandomize=True,
    database=None,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
# Hunting must explore: not derandomized, so every run looks at new examples
# (Hypothesis prints the seed-free `@reproduce_failure` blob for a failure).
settings.register_profile(
    "deep", settings.get_profile("rivulet"), max_examples=5000, derandomize=False,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "rivulet"))


@pytest.fixture(autouse=True)
def _fresh_process_state():
    """The one reset for module-level state that outlives a test. Tests
    run in random order (`pytest-randomly`), so anything one leaves behind
    decides another's outcome only under some orders; reset it here, never
    by hand in a test file.

    * `lib.ui.watchmarks`: the watched set between paints. A card built in
      one test must not wear another test's check.
    * `lib.ui.libraryaction`'s pending library writes: every landed toggle
      notes one, and a write left for `tt1` overrides the account record a
      later test reads through `apply_library_writes` (it failed CI only
      under the orders that ran a toggle test first).
    * `lib.ui.home._library_dirty`: a landed write sets it, and a later
      Home test would re-read its library on return.
    * `lib.stremio.addoncatalogs._catalog_cache`: whichever test first
      fetched a URL would decide every later test's hit or miss.
    * `lib.stremio.skipproviders._cache`: a lookup one test answered must
      not satisfy another's for the same episode without a request.
    * `lib.ui.previews`: one test's coverflow must not hand another test's
      `open_detail` a fallback it never set up.
    * `lib.ui.posterwarm`'s warmer (`_seen`, `_queue`, `_running`,
      `_thread`, `_serving`): a URL one test queued is "already seen" in
      the next, and a warmer left marked running swallows its batches.

    `home` imports Kodi, so it is never imported here: only a copy some
    test already loaded can hold the flag, and that is the copy reset.
    `posterwarm` is reset the same way, so its lazy Kodi imports never run
    here either. A
    module a test reloads under `install_kodi_stubs` starts fresh anyway and
    is discarded when the test ends; this runs before and after it, on the
    copies that stay in `sys.modules`."""

    def _clear():
        from lib.stremio import addoncatalogs, skipproviders
        from lib.ui import libraryaction, previews, watchmarks

        previews.forget_all()
        watchmarks.reset()
        libraryaction.clear_library_writes()
        addoncatalogs._catalog_cache.clear()
        skipproviders._cache.clear()
        home = sys.modules.get('lib.ui.home')
        if home is not None:
            home._library_dirty = False
        posterwarm = sys.modules.get('lib.ui.posterwarm')
        if posterwarm is not None:
            posterwarm.reset_warmer()
        # The ranking-feed memo; only a copy already imported (it imports Kodi).
        searchwindow = sys.modules.get('lib.ui.searchwindow')
        if searchwindow is not None:
            searchwindow._feed_memo.clear()

    _clear()
    yield
    _clear()


# --- hard network block (defense in depth) ----------------------------------
@pytest.fixture(autouse=True)
def _block_real_network(monkeypatch):
    """Fail loudly if any code path tries to open a real socket."""

    def _guard(*args, **kwargs):
        raise AssertionError("real network access attempted in a unit test")

    def _guard_connect(sock, *args, **kwargs):
        # urllib3 only closes the socket on OSError, so an AssertionError
        # raised from connect() leaked it. The leak surfaced as a
        # ResourceWarning in whichever later test the GC happened to run
        # under, which made unrelated tests fail at random.
        try:
            sock.close()
        except Exception:
            pass
        raise AssertionError("real network access attempted in a unit test")

    monkeypatch.setattr(socket.socket, "connect", _guard_connect)
    monkeypatch.setattr(socket, "create_connection", _guard)


# --- logo checks stay off the network --------------------------------------
@pytest.fixture(autouse=True)
def _no_logo_worker(monkeypatch):
    """lib/ui/logocheck.py asks logo hosts on a thread. Under test it only
    records what it was asked, and its answers start empty every test."""
    import lib.ui.logocheck as logocheck

    asked = []
    logocheck.forget_all()
    monkeypatch.setattr(logocheck, 'ask', lambda urls: asked.extend(u for u in (urls or ()) if u))
    monkeypatch.setattr(logocheck, 'asked', asked, raising=False)
    yield
    logocheck.forget_all()


# --- fake requests plumbing --------------------------------------------------
class FakeResponse:
    """Stand-in for requests.Response.

    `headers`/`iter_content`/`close` exist so `AddonClient._get_json()`
    (lib/stremio/addons.py), which streams the body itself to enforce a
    response-size cap, works against this fake exactly like it does
    against a real `requests.Response`; `json()` is kept too since
    `addoncatalogs.fetch_addon_catalog()` still calls it directly.
    """

    def __init__(self, json_data=None, status_code=200, text="", headers=None):
        self._json = {} if json_data is None else json_data
        self.status_code = status_code
        self.ok = 200 <= status_code < 400
        self.text = text or ""
        self.headers = {} if headers is None else headers
        self.closed = False

    def json(self):
        return self._json

    def iter_content(self, chunk_size=None):
        yield json.dumps(self._json).encode('utf-8')

    def close(self):
        self.closed = True

    def raise_for_status(self):
        if not self.ok:
            raise requests.exceptions.HTTPError(
                "%s error" % self.status_code, response=self
            )


class FakeSession:
    """Stand-in for a requests.Session instance (AddonClient.session /
    StremioAPI.session / ServerClient.session -- all three now pool one
    Session per client instance rather than opening a connection per call).
    """

    def __init__(self, responses=None, exc=None, url_responses=None):
        self.calls = []
        self._responses = list(responses or [])
        self._exc = exc
        #: url -> single response, or a list of responses consumed one per
        #: call to that same url (FIFO within that url only). Takes
        #: precedence over `_responses` for a url with an entry here.
        #: Exists so a test whose two calls race under a real thread pool
        #: (`fetch_addon_catalogs()`'s `map_bounded()` workers give no
        #: ordering guarantee across sources - see `lib.stremio.fanout`)
        #: can pick its response by url instead of by call order.
        self._url_responses = dict(url_responses or {})
        #: Guards `_responses`/`_url_responses` pop + `calls` append
        #: against exactly that same concurrent fan-out.
        self._lock = threading.Lock()

    def get(self, url, **kwargs):
        return self._respond("GET", url, kwargs)

    def post(self, url, **kwargs):
        return self._respond("POST", url, kwargs)

    def _respond(self, method, url, kwargs):
        with self._lock:
            self.calls.append({"method": method, "url": url, "kwargs": kwargs})
            if self._exc is not None:
                raise self._exc
            if url in self._url_responses:
                queued = self._url_responses[url]
                if isinstance(queued, list):
                    if not queued:
                        raise AssertionError("FakeSession: no queued url_responses left for %s" % url)
                    item = queued.pop(0)
                else:
                    item = queued
            else:
                if not self._responses:
                    raise AssertionError("FakeSession: no queued response for %s" % url)
                item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeRequests:
    """Patches the real `requests` module's get/post at the call site.

    Covers module-level `import requests` AND per-call lazy `import requests`
    since both resolve to the same cached module object in sys.modules.
    """

    def __init__(self, monkeypatch):
        self.calls = []
        self._get_queue = []
        self._post_queue = []
        monkeypatch.setattr(requests, "get", self._fake_get)
        monkeypatch.setattr(requests, "post", self._fake_post)

    def queue_get(self, item):
        self._get_queue.append(item)

    def queue_post(self, item):
        self._post_queue.append(item)

    def _fake_get(self, url, **kwargs):
        self.calls.append({"method": "GET", "url": url, "kwargs": kwargs})
        return self._pop(self._get_queue, url)

    def _fake_post(self, url, **kwargs):
        self.calls.append({"method": "POST", "url": url, "kwargs": kwargs})
        return self._pop(self._post_queue, url)

    @staticmethod
    def _pop(queue, url):
        if not queue:
            raise AssertionError("FakeRequests: no queued response for %s" % url)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def fake_requests(monkeypatch):
    """Patches requests.get/requests.post globally; returns the controller."""
    return FakeRequests(monkeypatch)


# --- fake xbmc* stub injection (opt-in) --------------------------------------
# The Kodi-facing layer (`lib.ui.*`) imports `xbmc`/`xbmcgui`/`xbmcplugin`/
# `xbmcaddon`/`xbmcvfs`, none of which exist off a real Kodi runtime. This
# fixture is intentionally NOT autouse: the pure-Python test files (this
# suite's majority) must never see xbmc injected into `sys.modules`.
@pytest.fixture
def kodi_stubs():
    """Factory fixture: `kodi_stubs(reload=(...), **config)` installs fresh
    fake xbmc*/xbmcgui/xbmcplugin/xbmcaddon/xbmcvfs modules (see
    `tests/kodistubs`) and (re)imports the given `lib.ui.*` dotted module
    names against them, returning a namespace with `.env` (the shared call
    recorder) plus one attribute per reloaded module, keyed by its last
    dotted component (`'lib.ui.compat'` -> `.compat`).

    `reload` differs per caller - each Kodi-facing module under test needs
    a different slice of `lib.ui.*` refreshed against the fakes. `**config`
    forwards straight to `install_kodi_stubs()` (addon_info/settings/
    localized/info_labels/dialog_inputs/cancel/monitor_abort).

    Every install this fixture makes is torn down, in reverse order, at
    test teardown - restoring `sys.modules` and the `lib.ui` package's
    leaf attributes exactly - so a test may call it more than once (e.g.
    to reload a different module slice partway through) without leaking
    state into later tests.
    """
    with contextlib.ExitStack() as stack:
        def _install(reload, **config):
            return stack.enter_context(install_kodi_stubs(reload=reload, **config))

        yield _install


# --- shared window-test helpers -----------------------------------------
# Every WindowXBMCMixin subclass under test/ is constructed with an
# identical 4-arg XML/skin signature and the XML filename is always the
# class's own name; centralising that (rather than re-typing the same
# constructor call in 6 test files) is what tests/test_*window*.py and
# test_catalogpicker.py's own `_make_window(mod)` wrappers now delegate to.
def make_window(window_cls, addon_path='/addon/path', skin='Default', res='1080i'):
    return window_cls(f'{window_cls.__name__}.xml', addon_path, skin, res)


def wire_store(module, store):
    """Points `module.get_store` at a fake Store - shared by every window
    test module that reads persisted state via `get_store()`."""
    module.get_store = lambda: store


def wire_client(module, client):
    """Points `module.get_client` at a fake AddonClient - shared by every
    window test module that talks to Stremio addons via `get_client()`."""
    module.get_client = lambda: client


def stub_confirm(monkeypatch, ctx, answer, capture=None):
    """Patches `lib.ui.dialogs.confirm` directly (already exhaustively
    covered by tests/test_dialogs.py) rather than driving a real
    `doModal()` - shared by every window test that only needs to prove its
    own confirm() call site passes the right heading/body/labels and
    reacts correctly to the yes/no result."""
    def _confirm(heading, body, yeslabel, nolabel):
        if capture is not None:
            capture.append((heading, body, yeslabel, nolabel))
        return answer

    monkeypatch.setattr(ctx.dialogs, 'confirm', _confirm)


def stub_choose(monkeypatch, ctx, answers, capture=None):
    """Patches `lib.ui.dialogs.choose` directly (already exhaustively
    covered by tests/test_dialogs.py) rather than driving a real
    `doModal()`. `answers` is either a single constant answer (every call
    returns it) or a list consumed in call order, needed by callers whose
    single onAction() can drive more than one choose() call (e.g. a
    top-level actions menu that opens a nested picker)."""
    remaining = list(answers) if isinstance(answers, (list, tuple)) else None

    def _choose(heading, rows):
        if capture is not None:
            capture.append((heading, list(rows)))
        return remaining.pop(0) if remaining is not None else answers

    monkeypatch.setattr(ctx.dialogs, 'choose', _choose)


@pytest.fixture(autouse=True)
def _loopback_opener_uses_patched_urlopen(monkeypatch):
    """The loopback probes go through `build_opener(...).open`; tests fake
    the network by patching `urllib.request.urlopen`, so route the opener's
    `open` to whatever `urlopen` currently is (the real `urlopen` builds
    its own opener, so it keeps the real one)."""
    import types
    import urllib.request

    real_urlopen = urllib.request.urlopen
    real_build_opener = urllib.request.build_opener

    def build_opener(*handlers):
        def open_(*args, **kwargs):
            if urllib.request.urlopen is real_urlopen:
                return real_build_opener(*handlers).open(*args, **kwargs)
            return urllib.request.urlopen(*args, **kwargs)

        return types.SimpleNamespace(open=open_)

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
