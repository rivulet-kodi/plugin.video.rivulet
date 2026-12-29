# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Tests for the playback-progress half of lib.service_runner: the
_RivuletPlayer subclass built by build_progress_player() -- resume seeks
(onAVStarted), local progress caching, and remote library sync (push) --
plus its pure should_push_now() and is_context_stale() helpers.
"""
import contextlib
import datetime
import os
import sys

import pytest

import lib.service_runner as service_runner
from tests.kodistubs import install_kodi_stubs
from tests.test_service_runner import _main_env

# ===========================================================================
# should_push_now
# ===========================================================================


def test_should_push_now_true_when_final_regardless_of_timing():
    now = datetime.datetime(2020, 1, 1, 0, 0, 0)
    assert service_runner.should_push_now(now, now, final=True) is True


def test_should_push_now_true_when_never_pushed_before():
    now = datetime.datetime(2020, 1, 1, 0, 0, 0)
    assert service_runner.should_push_now(None, now, final=False) is True


def test_should_push_now_false_before_interval_elapses():
    last = datetime.datetime(2020, 1, 1, 0, 0, 0)
    now = last + datetime.timedelta(seconds=service_runner.LIBRARY_PUSH_INTERVAL_SECONDS - 1)
    assert service_runner.should_push_now(last, now, final=False) is False


def test_should_push_now_true_once_interval_elapses():
    last = datetime.datetime(2020, 1, 1, 0, 0, 0)
    now = last + datetime.timedelta(seconds=service_runner.LIBRARY_PUSH_INTERVAL_SECONDS)
    assert service_runner.should_push_now(last, now, final=False) is True


def test_should_push_now_honors_custom_interval():
    last = datetime.datetime(2020, 1, 1, 0, 0, 0)
    now = last + datetime.timedelta(seconds=10)
    assert service_runner.should_push_now(last, now, final=False, interval=10) is True
    assert service_runner.should_push_now(last, now, final=False, interval=11) is False


# ===========================================================================
# build_progress_player: the xbmc.Player subclass tracking Rivulet playback
# ===========================================================================


class _FakeProgressStore:
    """Fake `lib.store.Store` surface `build_progress_player` needs --
    controllable and inspectable without touching a real filesystem."""

    def __init__(self, now_playing=None, auth=None, resume_offset_ms=None, set_progress_error=None):
        self._now_playing = now_playing
        self._auth = auth
        self._resume_offset_ms = resume_offset_ms
        self._set_progress_error = set_progress_error
        self.progress_calls = []       # [(type, id, video_id, position_ms, duration_ms, now), ...]
        self.progress_rows = {}        # (type, id, video_id) -> the stored row, as `Store.get_progress` returns it
        self.dismissals = {}           # (type, id) -> dismissed-at, as `Store.get_continue_dismissals` returns it
        self.now_playing_sets = []     # every set_now_playing() call, in order (incl. None to clear)

    def get_now_playing(self):
        return self._now_playing

    def set_now_playing(self, context):
        self.now_playing_sets.append(context)
        self._now_playing = context

    def get_resume_offset_ms(self):
        return self._resume_offset_ms

    def set_resume_offset_ms(self, offset_ms):
        self._resume_offset_ms = offset_ms

    def get_auth(self):
        return self._auth

    def set_progress(self, content_type, content_id, video_id, position_ms, duration_ms, now):
        if self._set_progress_error is not None:
            raise self._set_progress_error
        self.progress_calls.append((content_type, content_id, video_id, position_ms, duration_ms, now))
        self.progress_rows[(content_type, content_id, video_id)] = {
            'position_ms': position_ms, 'duration_ms': duration_ms, 'updated_at': now,
        }

    def get_progress(self, content_type, content_id, video_id=None):
        return self.progress_rows.get((content_type, content_id, video_id))

    def get_continue_dismissals(self):
        return dict(self.dismissals)


class _FakeProgressAPI:
    """Fake `lib.stremio.api.StremioAPI` surface the progress player's
    push path needs."""

    def __init__(self, datastore_get_result=None, datastore_get_error=None, datastore_put_error=None):
        self.datastore_get_calls = []
        self.datastore_put_calls = []
        self._datastore_get_result = [] if datastore_get_result is None else datastore_get_result
        self._datastore_get_error = datastore_get_error
        self._datastore_put_error = datastore_put_error

    def datastore_get(self, auth_key, collection='libraryItem', ids=None, all=True):
        self.datastore_get_calls.append((auth_key, collection, ids, all))
        if self._datastore_get_error is not None:
            raise self._datastore_get_error
        return self._datastore_get_result

    def datastore_put(self, auth_key, changes, collection='libraryItem'):
        self.datastore_put_calls.append((auth_key, collection, list(changes)))
        if self._datastore_put_error is not None:
            raise self._datastore_put_error


_CONTEXT = {
    'type': 'movie', 'id': 'tt1', 'video_id': None,
    'name': 'A Movie', 'poster': None, 'started_at': service_runner.library.iso8601_utc(),
}


@pytest.fixture(autouse=True)
def _fresh_context():
    """Restamp `_CONTEXT` before every test. Stamped once at import, it
    went stale (`MAX_STARTUP_AGE_SECONDS`) for any test that ran more than
    60 s after collection, and the player rejected it: the 3.8 CI leg with
    coverage crossed that line once the fuzz tests lengthened the suite."""
    _CONTEXT['started_at'] = service_runner.library.iso8601_utc()


@contextlib.contextmanager
def _progress_player_env(store, api, sync_enabled=True, spawn_fn=None, skip=None):
    """Builds one `build_progress_player()` instance against the shared
    fake `xbmc` module, with a plain list-based log recorder (`logs`)
    instead of a real `xbmc.log()` -- no full `main()` loop involved.
    Pushes run inline by default (`spawn_fn` swaps in a controllable
    worker spawner)."""
    with install_kodi_stubs(reload=()) as ctx:
        xbmc_mod = sys.modules['xbmc']
        logs = []

        def log_fn(level, message):
            logs.append((level, message))

        player = service_runner.build_progress_player(
            xbmc_mod, store, api, log_fn, lambda: sync_enabled,
            spawn_fn=spawn_fn or (lambda target: target()), skip=skip,
        )
        yield ctx.env, player, logs


def test_main_wires_sync_progress_through_pure_setting_bool(monkeypatch, tmp_path):
    """main()'s `sync_enabled_fn` passed to `build_progress_player()` must
    go through `lib.settings.setting_bool()` -- proven by mutating the raw
    `sync_progress` setting string to malformed/mixed-case values after
    main() wires the closure and checking each one matches what
    `lib.settings.setting_bool()` itself documents (never
    `addon.getSettingBool()`, which would coerce a malformed string to
    `False` instead of falling back to the True default)."""
    captured = {}

    def fake_build_progress_player(xbmc_module, store, api, log_fn, sync_enabled_fn, spawn_fn=None, skip=None):
        captured['sync_enabled_fn'] = sync_enabled_fn
        return object()

    monkeypatch.setattr(service_runner, 'build_progress_player', fake_build_progress_player)

    with _main_env(tmp_path, waitforabort=None, settings={'server_enable': True, 'sync_progress': True}) as ctx:
        ctx.xbmc.Monitor.abortRequested = lambda self: True
        service_runner.main()  # returns immediately; wires build_progress_player first

        sync_enabled_fn = captured['sync_enabled_fn']
        addon = ctx.env.addon

        addon.settings['sync_progress'] = 'not-a-bool'
        assert sync_enabled_fn() is True  # malformed falls back to the documented True default

        addon.settings['sync_progress'] = 'FALSE'
        assert sync_enabled_fn() is False  # mixed-case synonym still parses

        addon.settings['sync_progress'] = 'On'
        assert sync_enabled_fn() is True



# --- is_context_stale: pure staleness check ---------------------------------


@pytest.mark.parametrize('started_at', [None, '', 'not-a-timestamp', 12345])
def test_is_context_stale_true_when_started_at_missing_or_malformed(started_at):
    now = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    assert service_runner.is_context_stale(started_at, now, max_age_seconds=60) is True


def test_is_context_stale_true_once_older_than_max_age():
    started_at = '2020-01-01T00:00:00Z'
    now = datetime.datetime(2020, 1, 1, 0, 1, 1, tzinfo=datetime.timezone.utc)  # 61s later
    assert service_runner.is_context_stale(started_at, now, max_age_seconds=60) is True


def test_is_context_stale_false_at_exactly_max_age_boundary():
    started_at = '2020-01-01T00:00:00Z'
    now = datetime.datetime(2020, 1, 1, 0, 1, 0, tzinfo=datetime.timezone.utc)  # exactly 60s later
    assert service_runner.is_context_stale(started_at, now, max_age_seconds=60) is False


def test_is_context_stale_false_when_within_max_age():
    started_at = '2020-01-01T00:00:00Z'
    now = datetime.datetime(2020, 1, 1, 0, 0, 30, tzinfo=datetime.timezone.utc)
    assert service_runner.is_context_stale(started_at, now, max_age_seconds=60) is False


def test_is_context_stale_uses_module_default_max_age_when_omitted():
    started_at = '2020-01-01T00:00:00Z'
    now = (
        datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
        + datetime.timedelta(seconds=service_runner.MAX_STARTUP_AGE_SECONDS + 1)
    )
    assert service_runner.is_context_stale(started_at, now) is True


# --- onAVStarted: one-shot resume seek --------------------------------------


def test_onavstarted_seeks_when_resume_offset_queued_for_active_context():
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
    assert env.player_seek_calls == [45.0]
    assert store.get_resume_offset_ms() is None  # consumed exactly once




def test_onavstarted_clears_resume_offset_so_it_never_reseeks_twice():
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        player.onAVStarted()
    assert env.player_seek_calls == [45.0]  # only once


def test_onavstarted_noop_when_no_rivulet_context_active():
    """Kodi fires onAVStarted for ANY playback, not just Rivulet's --
    a queued resume offset must not leak into unrelated playback."""
    store = _FakeProgressStore(now_playing=None, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
    assert env.player_seek_calls == []
    assert store.get_resume_offset_ms() == 45000  # left untouched


def test_onavstarted_noop_when_no_resume_offset_queued():
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=None)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
    assert env.player_seek_calls == []


@pytest.mark.parametrize('started_at', [
    '2000-01-01T00:00:00Z',  # far older than MAX_STARTUP_AGE_SECONDS
    'not-a-timestamp',       # malformed
    None,                    # missing
])
def test_onavstarted_clears_stale_or_malformed_context_instead_of_seeking(started_at):
    stale_context = dict(_CONTEXT, started_at=started_at)
    store = _FakeProgressStore(now_playing=stale_context, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
    assert env.player_seek_calls == []  # never accepted, so never seeks
    assert store.get_now_playing() is None
    assert store.get_resume_offset_ms() is None


# --- sample_if_playing / local progress cache (ms conversion) --------------


def test_sample_if_playing_writes_local_progress_cache_with_ms_conversion():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accept the context so sample_if_playing() actually flushes
        env.player_is_playing = True
        env.player_get_time = 12.5
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    assert store.progress_calls == [('movie', 'tt1', None, 12500, 100000, store.progress_calls[0][5])]


def test_sample_if_playing_noop_when_not_playing_video():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        env.player_is_playing = False
        player.sample_if_playing()
    assert store.progress_calls == []


def test_sample_if_playing_noop_when_no_rivulet_context_active():
    store = _FakeProgressStore(now_playing=None)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    assert store.progress_calls == []


def test_sample_if_playing_skips_zero_duration_sample():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accept the context so sample_if_playing() actually flushes
        env.player_is_playing = True
        env.player_get_time = 0.0
        env.player_get_total_time = 0.0
        player.sample_if_playing()
    assert store.progress_calls == []


def test_sample_if_playing_rejects_stale_unaccepted_persisted_context():
    """A context this Player instance never accepted via onAVStarted --
    e.g. a crashed previous session's leftover now_playing.json -- must
    not be sampled once its started_at is stale, and must be cleared so
    it can never leak into a later unrelated video."""
    stale_context = dict(_CONTEXT, started_at='2000-01-01T00:00:00Z')
    store = _FakeProgressStore(now_playing=stale_context, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    assert store.progress_calls == []
    assert store.get_now_playing() is None
    assert store.get_resume_offset_ms() is None


def test_sample_if_playing_preserves_accepted_context_regardless_of_started_at_age(monkeypatch):
    """Once onAVStarted() has accepted a context, sample_if_playing() must
    keep sampling it for the rest of a long playback no matter how old
    started_at looks by wall-clock time -- proven by making the
    staleness check itself always report "stale" and showing the
    already-accepted context is still sampled regardless."""
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accepts the fresh context
        monkeypatch.setattr(service_runner, 'is_context_stale', lambda *a, **kw: True)
        env.player_is_playing = True
        env.player_get_time = 500.0
        env.player_get_total_time = 1000.0
        player.sample_if_playing()
    assert store.progress_calls == [('movie', 'tt1', None, 500000, 1000000, store.progress_calls[0][5])]
    assert store.get_now_playing() is not None



def test_sample_if_playing_waits_for_onavstarted_on_fresh_unaccepted_context():
    """A freshly-written context that onAVStarted has not yet accepted --
    e.g. Kodi is still opening the resolved URL -- must be left
    completely alone: no local flush, no remote push, and no premature
    clearing, until onAVStarted actually accepts it or it goes stale."""
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    assert store.progress_calls == []
    assert api.datastore_put_calls == []
    assert store.get_now_playing() is not None  # not cleared -- still fresh, just not yet accepted


# --- onPlayBackStopped/onPlayBackEnded: final flush + context clear --------


def test_onplaybackstopped_flushes_local_cache_and_clears_context():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accept the context so the stop below actually flushes
        env.player_is_playing = True
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()  # the periodic tick whose sample the stop replays
        store.progress_calls.clear()
        env.player_is_playing = False
        player.onPlayBackStopped()
    assert store.progress_calls == [('movie', 'tt1', None, 50000, 100000, store.progress_calls[0][5])]
    assert store.get_now_playing() is None


def test_onplaybackended_flushes_local_cache_and_clears_context():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accept the context so the end below actually flushes
        env.player_is_playing = True
        env.player_get_time = 99.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
        store.progress_calls.clear()
        env.player_is_playing = False
        player.onPlayBackEnded()
    assert store.progress_calls == [('movie', 'tt1', None, 99000, 100000, store.progress_calls[0][5])]
    assert store.get_now_playing() is None


@pytest.mark.parametrize('callback', ['onPlayBackStopped', 'onPlayBackEnded', 'onPlayBackError'])
def test_final_flush_never_calls_the_player_getters(callback):
    """Kodi's Python layer logs `EXCEPTION: Kodi is not playing any media
    file` for every getTime()/getTotalTime() raised once the player has
    closed - even when the caller catches it (kodi.log 01:08:00.137, 0.15s
    after CloseFile() returned). The stop/end/error callbacks fire only after
    that point, so the final flush must not touch the getters at all - and
    must still save the last position from the periodic sample."""
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
        store.progress_calls.clear()
        env.player_is_playing = False
        time_calls, total_calls = env.player_get_time_calls, env.player_get_total_time_calls
        getattr(player, callback)()
        assert (env.player_get_time_calls, env.player_get_total_time_calls) == (time_calls, total_calls)
    assert store.progress_calls == [('movie', 'tt1', None, 50000, 100000, store.progress_calls[0][5])]




_NOT_PLAYING = 'Kodi is not playing any media file'


def _player_unreadable_after_stop(env, position_s=50.0, total_s=100.0):
    """Mimic Kodi: `getTime()`/`getTotalTime()` work while playing and raise
    `RuntimeError("Kodi is not playing any media file")` once playback has
    stopped - which is when `onPlayBackStopped`/`Ended`/`Error` run (kodi.log:
    the exception lands ~0.1s after `CVideoPlayer::CloseFile()`). Returns the
    callable that flips the fake player to the stopped state."""
    state = {'stopped': False}

    def _read(value):
        def _get(_calls):
            if state['stopped']:
                raise RuntimeError(_NOT_PLAYING)
            return value
        return _get

    env.player_is_playing = True
    env.player_get_time = _read(position_s)
    env.player_get_total_time = _read(total_s)

    def stop():
        state['stopped'] = True
        env.player_is_playing = False
    return stop


@pytest.mark.parametrize('callback', ['onPlayBackStopped', 'onPlayBackEnded', 'onPlayBackError'])
def test_final_flush_replays_last_periodic_sample_when_player_is_already_closed(callback):
    """The final flush used to call `getTime()` from the stop/end callback,
    where Kodi always raises 'Kodi is not playing any media file' (live log:
    one "playback sample failed" warning per playback) - so the last position
    was never recorded or pushed. It must replay the newest periodic sample
    instead, quietly."""
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        stop = _player_unreadable_after_stop(env, position_s=50.0, total_s=100.0)
        player.sample_if_playing()  # periodic tick while still playing: caches 50s/100s
        assert len(store.progress_calls) == 1
        stop()
        getattr(player, callback)()
        warnings = [msg for level, msg in logs if level == sys.modules['xbmc'].LOGWARNING]
    # Final flush bypasses both throttles: a second local write + a second push.
    assert [call[3:5] for call in store.progress_calls] == [(50000, 100000), (50000, 100000)]
    assert len(api.datastore_put_calls) == 2
    assert store.get_now_playing() is None
    assert warnings == []


def test_final_flush_without_any_prior_sample_is_quiet_and_still_cleans_up():
    """Playback that ended before the first periodic tick has nothing to
    replay: nothing is written, nothing alarming is logged, and the
    unconditional now-playing/resume-offset cleanup still runs."""
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        stop = _player_unreadable_after_stop(env)
        stop()
        player.onPlayBackStopped()
        warnings = [msg for level, msg in logs if level == sys.modules['xbmc'].LOGWARNING]
    assert store.progress_calls == []
    assert store.get_now_playing() is None
    assert store.get_resume_offset_ms() is None
    assert warnings == []


def test_final_flush_never_replays_a_previous_playbacks_sample():
    """The cached sample belongs to one accepted playback: after it ends, a
    new playback that stops before its own first tick must not inherit it."""
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        stop = _player_unreadable_after_stop(env, position_s=50.0)
        player.sample_if_playing()
        stop()
        player.onPlayBackStopped()  # first playback: replays its own sample
        assert len(store.progress_calls) == 2

        store.set_now_playing(dict(_CONTEXT, id='tt2', started_at=service_runner.library.iso8601_utc()))
        player.onAVStarted()  # accepts the second playback
        player.onPlayBackStopped()  # stops before any tick; the player is unreadable
    assert len(store.progress_calls) == 2  # nothing written for tt2


def test_periodic_sample_read_failure_is_still_a_warning():
    """Only the final flush treats an unreadable player as expected: a
    periodic read that fails while Kodi claims to be playing is unexpected
    and stays visible."""
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True

        def _boom(_calls):
            raise RuntimeError(_NOT_PLAYING)
        env.player_get_time = _boom
        player.sample_if_playing()
    assert store.progress_calls == []
    assert any('playback sample failed' in msg for _level, msg in logs)


def test_onplaybackstopped_noop_when_no_rivulet_context_active():
    store = _FakeProgressStore(now_playing=None)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onPlayBackStopped()
    assert store.progress_calls == []


def test_onplaybackerror_before_av_started_clears_context_and_resume_offset():
    """A resolved stream that fails before Kodi ever reaches AV start
    (dead/expired link, unsupported codec) fires ONLY onPlayBackError,
    never onAVStarted/onPlayBackStopped/onPlayBackEnded -- the queued
    resume offset and now-playing context must still be cleared, and the
    never-accepted context must never be locally flushed or pushed to
    the remote library, so a later unrelated video can't inherit
    either."""
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=45000, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        env.window_properties[10000] = {'script.trakt.ids': '{}'}
        player.onPlayBackError()
        # script.trakt has no error callback of its own to drop the ids in.
        assert env.window_properties[10000] == {}
    assert store.get_now_playing() is None
    assert store.get_resume_offset_ms() is None
    assert store.progress_calls == []  # never accepted -> no local flush
    assert api.datastore_put_calls == []  # never accepted -> no remote push


def test_stop_of_the_previous_video_does_not_wipe_the_new_playbacks_context():
    """`lib.ui.player` writes the new now-playing context and resume offset
    BEFORE `Player.play()`, and `play()` over a running video first stops
    it: that stop callback can land before the new item's onAVStarted.
    Clearing then would strip the new playback of its context and queued
    resume seek."""
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # first video accepted
        new_context = dict(_CONTEXT, id='tt2', started_at=service_runner.library.iso8601_utc())
        store.set_now_playing(new_context)
        store.set_resume_offset_ms(45000)
        env.window_properties[10000] = {'script.trakt.ids': '{}'}
        player.onPlayBackStopped()  # the FIRST video's stop callback
        assert store.get_now_playing() == new_context
        assert store.get_resume_offset_ms() == 45000
        assert env.window_properties[10000] == {'script.trakt.ids': '{}'}  # the new playback's

        env.player_get_time = 1.0
        env.player_get_total_time = 100.0
        player.onAVStarted()  # the new item starts: it still finds its context + seek
        assert store.get_resume_offset_ms() is None
        assert player._accepted_key == service_runner._context_key(new_context)


def test_stop_of_an_unrelated_video_leaves_a_pending_context_alone():
    """Nothing accepted yet and the new item is already opening: a stop
    callback cannot be about the context waiting for its onAVStarted (a
    non-Rivulet video that was playing)."""
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        env.player_is_playing = True
        player.onPlayBackStopped()
        player.onPlayBackEnded()
    assert store.get_now_playing() == _CONTEXT
    assert store.get_resume_offset_ms() == 45000


@pytest.mark.parametrize('callback', ['onPlayBackStopped', 'onPlayBackEnded'])
def test_stop_during_the_open_phase_drops_the_context_and_resume_offset(callback):
    """The user stops before onAVStarted and nothing else is playing: the
    context must not survive its 60 s window, or the next unrelated video
    (a trailer, a library item) would be seeked and have its progress
    pushed under this title."""
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=45000, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        env.player_is_playing = False
        getattr(player, callback)()
        assert store.get_now_playing() is None
        assert store.get_resume_offset_ms() is None
        env.player_is_playing = True
        env.player_get_time = 5.0
        env.player_get_total_time = 100.0
        player.onAVStarted()  # the trailer starts
        player.sample_if_playing()
    assert store.progress_calls == []
    assert api.datastore_put_calls == []


def test_is_sampling_follows_the_accepted_context():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        assert player.is_sampling() is False
        player.onAVStarted()
        assert player.is_sampling() is True
        player.onPlayBackStopped()
        assert player.is_sampling() is False


def test_pause_resume_and_seek_refresh_the_sample_replayed_at_stop():
    """The final flush replays `_last_sample`; without a periodic tick in
    between it would write nothing. Callbacks delivered while the player is
    valid keep it current, memory only (no local write, no push)."""
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        env.player_get_total_time = 100.0
        player.onAVStarted()
        env.player_get_time = 30.0
        player.onPlayBackPaused()
        assert store.progress_calls == []
        env.player_get_time = 60.0
        player.onPlayBackSeek(60000, 30000)
        env.player_get_time = 61.0
        player.onPlayBackResumed()
        env.player_get_time = None  # player closed: getTime would raise
        player.onPlayBackStopped()
    assert store.progress_calls[-1][3:5] == (61000, 100000)


def test_resume_seek_target_is_remembered_as_the_sample():
    store = _FakeProgressStore(now_playing=_CONTEXT, resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        env.player_get_total_time = 100.0
        env.player_get_time = 0.0  # the seek is asynchronous
        player.onAVStarted()
        player.onPlayBackStopped()
    assert store.progress_calls[-1][3:5] == (45000, 100000)


# --- the push runs on a worker, never on the caller -------------------------


class _ManualSpawner:
    """Captures worker targets instead of running them, so a test decides
    when (and whether) the push thread makes progress."""

    def __init__(self):
        self.targets = []

    def __call__(self, target):
        self.targets.append(target)


def _tick_while_playing(env, player, position=50.0):
    env.player_is_playing = True
    env.player_get_time = position
    env.player_get_total_time = 100.0
    player.sample_if_playing()


def test_push_does_not_block_the_sampling_tick():
    """Two API round trips with multi-second timeouts must never run on
    `main()`'s supervision tick: the tick only queues the push."""
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    spawner = _ManualSpawner()
    with _progress_player_env(store, api, sync_enabled=True, spawn_fn=spawner) as (env, player, logs):
        player.onAVStarted()
        _tick_while_playing(env, player)
        assert store.progress_calls  # local cache is written inline
        assert api.datastore_get_calls == [] and api.datastore_put_calls == []  # network is not
        assert len(spawner.targets) == 1
        assert player.drain_pushes(0) is False
        spawner.targets[0]()  # the worker runs
        assert len(api.datastore_put_calls) == 1
        assert player.drain_pushes(0) is True


def test_final_push_queues_behind_an_in_flight_push_and_is_never_dropped():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    spawner = _ManualSpawner()
    with _progress_player_env(store, api, sync_enabled=True, spawn_fn=spawner) as (env, player, logs):
        player.onAVStarted()
        _tick_while_playing(env, player, position=50.0)  # first periodic push, still queued
        env.player_is_playing = False
        player.onPlayBackStopped()  # final push while the worker has not run yet
        assert len(spawner.targets) == 1  # one worker serves both
        spawner.targets[0]()
    positions = [call[2][0]['state']['timeOffset'] for call in api.datastore_put_calls]
    assert positions == [50000, 50000]  # periodic, then the final one


def test_periodic_push_is_dropped_while_one_is_already_queued():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    spawner = _ManualSpawner()
    with _progress_player_env(store, api, sync_enabled=True, spawn_fn=spawner) as (env, player, logs):
        player.onAVStarted()
        _tick_while_playing(env, player)
        player._last_pushed_at = None  # make the next tick due again
        _tick_while_playing(env, player, position=60.0)
        spawner.targets[0]()
    assert len(api.datastore_put_calls) == 1


def test_push_worker_survives_a_failing_push_and_runs_the_next_one():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_error=RuntimeError('network down'))
    spawner = _ManualSpawner()
    with _progress_player_env(store, api, sync_enabled=True, spawn_fn=spawner) as (env, player, logs):
        player.onAVStarted()
        _tick_while_playing(env, player)
        env.player_is_playing = False
        player.onPlayBackStopped()
        spawner.targets[0]()
    assert len(api.datastore_get_calls) == 2  # both attempted
    assert player.drain_pushes(0) is True


def test_onplaybackerror_flush_failure_still_clears_context_and_resume_offset():
    """The final flush is best-effort: a sampling failure (e.g. a broken
    local progress-cache write) must never prevent the unconditional
    now-playing/resume-offset cleanup below it."""
    store = _FakeProgressStore(
        now_playing=_CONTEXT, resume_offset_ms=45000, set_progress_error=OSError('disk full'),
    )
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accept the context so the error path below actually attempts a flush
        # Seed the periodic sample the final flush replays (a real tick would
        # itself hit the failing progress write below).
        player._last_sample = (service_runner._context_key(_CONTEXT), 50000, 100000)
        player.onPlayBackError()  # must not raise
    assert store.get_now_playing() is None
    assert store.get_resume_offset_ms() is None
    assert any('final flush failed' in msg for _level, msg in logs)


# --- push to the Stremio API: gating, merge, failure handling --------------


def test_push_skipped_when_sync_setting_disabled_zero_api_calls():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    assert api.datastore_get_calls == []
    assert api.datastore_put_calls == []
    assert store.progress_calls  # local cache still written regardless


def test_push_skipped_when_logged_out_zero_api_calls():
    """A logged-out user gets local progress/resume with ZERO API calls,
    even with sync_progress enabled."""
    store = _FakeProgressStore(now_playing=_CONTEXT, auth=None)
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    assert api.datastore_get_calls == []
    assert api.datastore_put_calls == []
    assert store.progress_calls  # local cache still written regardless




def test_push_merges_existing_remote_item_preserving_watched_bitfield():
    existing = {
        '_id': 'tt1', 'name': 'A Movie', 'type': 'movie', 'poster': None,
        'posterShape': 'poster', 'removed': False, 'temp': False,
        '_ctime': '2019-01-01T00:00:00Z', '_mtime': '2019-01-01T00:00:00Z',
        'state': {
            'lastWatched': '2019-01-01T00:00:00Z', 'timeWatched': 0, 'timeOffset': 0,
            'overallTimeWatched': 0, 'timesWatched': 0, 'flaggedWatched': 0,
            'duration': 0, 'video_id': None, 'watched': 'REAL-BITFIELD', 'noNotif': False,
        },
        'behaviorHints': {'defaultVideoId': None, 'featuredVideoId': None, 'hasScheduledVideos': False},
    }
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[existing])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    assert api.datastore_get_calls == [('tok', 'libraryItem', ['tt1'], False)]
    assert len(api.datastore_put_calls) == 1
    auth_key, collection, changes = api.datastore_put_calls[0]
    assert (auth_key, collection) == ('tok', 'libraryItem')
    assert changes[0]['state']['watched'] == 'REAL-BITFIELD'  # carried over untouched
    assert changes[0]['state']['timeOffset'] == 50000
    assert changes[0]['state']['duration'] == 100000


def test_push_builds_fresh_item_when_no_existing_remote_item():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
    changes = api.datastore_put_calls[0][2]
    assert changes[0]['_id'] == 'tt1'
    assert changes[0]['state']['watched'] is None


def test_push_failure_is_logged_and_local_cache_still_written():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_error=RuntimeError('network down'))
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 50.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()  # must not raise
    assert store.progress_calls  # local cache written before the push attempt
    assert api.datastore_put_calls == []
    assert any('library push failed' in msg for _level, msg in logs)


def test_push_throttled_between_consecutive_samples():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
        player.sample_if_playing()
    assert len(store.progress_calls) == 1  # local write also throttled on the second sample
    assert len(api.datastore_put_calls) == 1  # push throttled on the second sample




def test_final_flush_bypasses_the_push_throttle():
    store = _FakeProgressStore(now_playing=_CONTEXT, auth={'authKey': 'tok'})
    api = _FakeProgressAPI()
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
        player.onPlayBackStopped()
    assert len(api.datastore_put_calls) == 2  # the final flush always pushes


# --- local progress-cache write cadence (bounded write cost) ---------------


def test_local_progress_write_throttled_between_consecutive_samples():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()
        player.sample_if_playing()
    assert len(store.progress_calls) == 1  # second sample arrives well within the write interval


def test_final_flush_bypasses_local_progress_write_throttle():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()   # first local write
        player.onPlayBackStopped()   # final flush must persist regardless of cadence
    assert len(store.progress_calls) == 2


def test_onavstarted_accepting_new_context_resets_local_write_cadence():
    """Kodi fires `onAVStarted` for every new video, not only after this
    Player instance's previous `onPlayBackStopped`/`onPlayBackEnded` ran
    -- so accepting a brand-new context must reset the local-write
    cadence, otherwise its first sample could be silently suppressed by
    cadence state left over from the PREVIOUS session."""
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accepts context A
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()  # writes A's first sample

        other_context = dict(_CONTEXT, id='tt2', started_at=service_runner.library.iso8601_utc())
        store.set_now_playing(other_context)
        player.onAVStarted()  # accepts context B without an intervening terminate

        env.player_get_time = 20.0
        env.player_get_total_time = 200.0
        player.sample_if_playing()  # B's first sample must not be throttled
    assert len(store.progress_calls) == 2
    assert store.progress_calls[-1][:2] == ('movie', 'tt2')


def test_terminate_resets_local_write_cadence_for_next_session():
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.onAVStarted()  # accepts context A
        env.player_is_playing = True
        env.player_get_time = 10.0
        env.player_get_total_time = 100.0
        player.sample_if_playing()   # A's first (and only) local write
        player.onPlayBackStopped()   # terminate: final flush + cadence reset

        other_context = dict(_CONTEXT, id='tt2', started_at=service_runner.library.iso8601_utc())
        store.set_now_playing(other_context)
        player.onAVStarted()  # accepts context B
        env.player_get_time = 20.0
        env.player_get_total_time = 200.0
        player.sample_if_playing()   # B's first sample must not be throttled
    # A: 1 sample write + 1 final-flush write; B: 1 more write.
    assert len(store.progress_calls) == 3
    assert store.progress_calls[-1][:2] == ('movie', 'tt2')



# ===========================================================================
# ProgressPuller (issue #74: account watch state -> local progress cache)
# ===========================================================================


class _PullApi:
    def __init__(self, meta, records):
        self.meta = meta
        self.records = records
        self.calls = []
        self.fail = None

    def datastore_meta(self, auth_key):
        if self.fail:
            raise self.fail
        return self.meta

    def datastore_get(self, auth_key, ids=None, all=True):
        self.calls.append((auth_key, ids, all))
        if all:
            return list(self.records.values())
        return [self.records[i] for i in ids]


def _pull_record(item_id, offset, last_watched):
    return {"_id": item_id, "type": "movie", "removed": False, "temp": True,
            "state": {"lastWatched": last_watched, "timeOffset": offset, "duration": 10000,
                      "flaggedWatched": 0, "video_id": item_id}}


class _DoneWorker:
    def is_alive(self):
        return False


def _run_inline(target):
    target()
    return _DoneWorker()


def _puller(tmp_path, api, playing=False, sync=True, abort=lambda: False, spawn=_run_inline):
    from lib.store import Store

    store = Store(str(tmp_path / "data"))
    store.set_auth({"authKey": "k1", "user": {}})
    clock = [1000.0]
    logs = []
    puller = service_runner.ProgressPuller(
        store, api, lambda level, msg: logs.append((level, msg)),
        service_runner.LogLevels("I", "W", "E"),
        lambda: sync, lambda: playing, abort, clock=lambda: clock[0], spawn_fn=spawn,
    )
    return puller, store, clock, logs


def test_progress_puller_full_then_incremental(tmp_path):
    api = _PullApi([["tt1", 1], ["tt2", 1]], {
        "tt1": _pull_record("tt1", 4000, "2099-01-01T00:00:00Z"),
        "tt2": _pull_record("tt2", 5000, "2099-01-01T00:00:00Z"),
    })
    puller, store, clock, _ = _puller(tmp_path, api)
    puller.poll()
    assert api.calls == [("k1", None, True)]
    assert store.get_progress("movie", "tt1")["position_ms"] == 4000

    puller.poll()  # not due yet
    assert len(api.calls) == 1

    api.meta = [["tt1", 2], ["tt2", 1]]
    api.records["tt1"] = _pull_record("tt1", 7000, "2099-01-01T00:01:00Z")
    clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
    puller.poll()
    assert api.calls[-1] == ("k1", ["tt1"], False)
    assert store.get_progress("movie", "tt1")["position_ms"] == 7000


def test_progress_puller_keeps_the_library_cache_full_then_incremental(tmp_path):
    """The watched check reads `library.json`: a full pull writes every
    record, an incremental one updates the changed ones in place and drops
    those the account no longer lists."""
    api = _PullApi([["tt1", 1], ["tt2", 1]], {
        "tt1": _pull_record("tt1", 4000, "2099-01-01T00:00:00Z"),
        "tt2": _pull_record("tt2", 5000, "2099-01-01T00:00:00Z"),
    })
    puller, store, clock, _ = _puller(tmp_path, api)
    puller.poll()
    assert sorted(r["_id"] for r in store.get_library_cache()) == ["tt1", "tt2"]

    watched = _pull_record("tt1", 0, "2099-01-01T00:01:00Z")
    watched["state"]["timesWatched"] = 1
    api.meta = [["tt1", 2], ["tt3", 1]]
    api.records = {"tt1": watched, "tt3": _pull_record("tt3", 1000, "2099-01-01T00:00:00Z")}
    clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
    puller.poll()
    assert api.calls[-1] == ("k1", ["tt1", "tt3"], False)
    cache = {r["_id"]: r for r in store.get_library_cache()}
    assert sorted(cache) == ["tt1", "tt3"]
    assert cache["tt1"]["state"]["timesWatched"] == 1


def test_progress_puller_pulls_everything_after_an_incremental_the_cache_could_not_take(tmp_path):
    api = _PullApi([["tt1", 1]], {"tt1": _pull_record("tt1", 4000, "2099-01-01T00:00:00Z")})
    puller, store, clock, _ = _puller(tmp_path, api)
    puller.poll()
    os.remove(os.path.join(store.data_dir, "library.json"))
    api.meta = [["tt1", 2]]
    for _ in range(2):
        clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
        puller.poll()
    assert [c[2] for c in api.calls] == [True, False, True]
    assert [r["_id"] for r in store.get_library_cache()] == ["tt1"]


def _series_record(item_id):
    return {"_id": item_id, "type": "series", "removed": False, "temp": False, "_mtime": "2026-10-01T00:00:00Z",
            "state": {"lastWatched": "2026-10-01T00:00:00Z", "timeOffset": 0, "duration": 0,
                      "flaggedWatched": 0, "video_id": item_id + ":1:1"}}


_CINEMETA = {
    "transportUrl": "https://v3-cinemeta.strem.io/manifest.json",
    "manifest": {"id": "com.linvo.cinemeta", "types": ["series"], "idPrefixes": ["tt"],
                 "resources": ["catalog"],
                 "catalogs": [{"type": "series", "id": "last-videos",
                               "extra": [{"name": "lastVideosIds", "isRequired": True}]}]},
}


class _LastVideosClient:
    def __init__(self):
        self.calls = []
        self.fail = False

    def catalog_detailed(self, base, rtype, cid, extra):
        from lib.stremio.addons import AddonError

        self.calls.append(extra)
        if self.fail:
            raise AddonError("down")
        return [{"id": "tt1", "videos": [{"id": "tt1:1:2", "released": "2026-10-20T00:00:00Z"}]}]


def test_progress_puller_refreshes_last_videos_every_six_hours(tmp_path):
    """#99: the new-episode list Continue reads; a run where every
    catalog failed keeps the old file and retries on the next pull."""
    from lib.store import Store

    api = _PullApi([["tt1", 1]], {"tt1": _series_record("tt1")})
    client = _LastVideosClient()
    store = Store(str(tmp_path / "data"))
    store.set_auth({"authKey": "k1", "user": {}})
    store.set_addons([_CINEMETA])
    clock = [1000.0]
    puller = service_runner.ProgressPuller(
        store, api, lambda level, msg: None, service_runner.LogLevels("I", "W", "E"),
        lambda: True, lambda: False, lambda: False, clock=lambda: clock[0], spawn_fn=_run_inline,
        client_factory=lambda: client,
    )
    puller.poll()
    assert client.calls == [[("lastVideosIds", "tt1")]]
    assert store.get_last_videos() == {"tt1": [["tt1:1:2", "2026-10-20T00:00:00Z"]]}

    clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
    puller.poll()
    assert len(client.calls) == 1  # library pulled again, last videos not due

    client.fail = True
    clock[0] += service_runner.LAST_VIDEOS_INTERVAL_SECONDS
    puller.poll()
    assert store.get_last_videos() == {"tt1": [["tt1:1:2", "2026-10-20T00:00:00Z"]]}
    client.fail = False
    clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
    puller.poll()
    assert len(client.calls) == 3

    store.set_auth(None)
    puller.poll()
    assert store.get_last_videos() == {}


@pytest.mark.parametrize("stand_down", ["sign_out", "sync_off", "another_account"])
def test_progress_puller_drops_the_library_cache_it_can_no_longer_keep(tmp_path, stand_down):
    """Nothing would keep the copy current, so a mark cleared elsewhere
    would stay on this device's posters."""
    api = _PullApi([["tt1", 1]], {"tt1": _pull_record("tt1", 4000, "2099-01-01T00:00:00Z")})
    sync = [True]
    from lib.store import Store

    store = Store(str(tmp_path / "data"))
    store.set_auth({"authKey": "k1", "user": {}})
    puller = service_runner.ProgressPuller(
        store, api, lambda level, msg: None, service_runner.LogLevels("I", "W", "E"),
        lambda: sync[0], lambda: False, lambda: False, clock=lambda: 1000.0, spawn_fn=_run_inline,
    )
    puller.poll()
    assert store.get_library_cache()
    if stand_down == "sign_out":
        store.set_auth(None)
    elif stand_down == "sync_off":
        sync[0] = False
    else:
        from lib.stremio.api import ApiError

        # The new account's first pull fails: the old copy must still go.
        api.fail = ApiError("offline")
        store.set_auth({"authKey": "k2", "user": {}})
    puller.poll()
    assert store.get_library_cache() == []


def test_progress_puller_new_login_pulls_immediately(tmp_path):
    api = _PullApi([], {})
    puller, store, _, _ = _puller(tmp_path, api)
    puller.poll()
    store.set_auth({"authKey": "k2", "user": {}})
    puller.poll()
    assert [c[0] for c in api.calls] == ["k1", "k2"]


def test_progress_puller_skips_while_playing_or_disabled(tmp_path):
    api = _PullApi([], {})
    puller, _, _, _ = _puller(tmp_path, api, playing=True)
    puller.poll()
    puller2, _, _, _ = _puller(tmp_path, api, sync=False)
    puller2.poll()
    assert api.calls == []


def test_progress_puller_failure_is_logged_not_raised(tmp_path):
    from lib.stremio.api import ApiError

    api = _PullApi([], {})
    api.fail = ApiError("boom")
    puller, _, clock, logs = _puller(tmp_path, api)
    puller.poll()
    assert logs and logs[-1][0] == "W"
    api.fail = None
    clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
    puller.poll()
    assert api.calls == [("k1", None, True)]


def test_progress_puller_batches_incremental_fetch_and_ignores_junk_meta(tmp_path, monkeypatch):
    monkeypatch.setattr(service_runner, "LIBRARY_PULL_BATCH", 1)
    api = _PullApi([["tt1", 1], ["tt2", 1], "junk"], {
        "tt1": _pull_record("tt1", 4000, "2099-01-01T00:00:00Z"),
        "tt2": _pull_record("tt2", 5000, "2099-01-01T00:00:00Z"),
    })
    puller, _, clock, _ = _puller(tmp_path, api)
    puller.poll()
    api.meta = [["tt1", 2], ["tt2", 2], "junk"]
    clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
    puller.poll()
    assert [c[1] for c in api.calls[1:]] == [["tt1"], ["tt2"]]


def test_progress_puller_abort_stops_before_fetching_or_writing(tmp_path):
    api = _PullApi([["tt1", 1]], {"tt1": _pull_record("tt1", 4000, "2099-01-01T00:00:00Z")})
    puller, store, _, _ = _puller(tmp_path, api, abort=lambda: True)
    puller.poll()
    assert api.calls == []
    assert store.get_progress("movie", "tt1") is None


def test_progress_puller_runs_one_worker_at_a_time(tmp_path):
    class _Busy:
        def is_alive(self):
            return True

    spawned = []
    api = _PullApi([], {})
    puller, store, clock, _ = _puller(tmp_path, api, spawn=lambda target: spawned.append(target) or _Busy())
    puller.poll()
    store.set_auth({"authKey": "k2", "user": {}})
    clock[0] += service_runner.LIBRARY_PULL_INTERVAL_SECONDS
    puller.poll()
    assert len(spawned) == 1


# --- stremio-core 0.71 playback semantics through the service ---------------


def _series_context(**extra):
    context = dict(_CONTEXT, type='series', video_id='tt1:1:1', started_at=service_runner.library.iso8601_utc())
    context.update(extra)
    return context


def _account_record(**state):
    from lib import library
    item = library.build_library_item({'id': 'tt1', 'type': 'series', 'name': 'Show'})
    item['removed'] = False
    item['temp'] = False
    item['state'].update({'video_id': 'tt1:1:1', 'duration': 100000_000 // 1000, **state})
    return item


def _play_through(env, player, positions, total=100.0):
    env.player_is_playing = True
    env.player_get_total_time = total
    for position in positions:
        env.player_get_time = position
        player.sample_if_playing()


def test_a_finished_episode_advances_the_account_record_to_the_next_one():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        _play_through(env, player, [2.0, 95.0])
        player.onPlayBackEnded()
    final = api.datastore_put_calls[-1][2][0]['state']
    assert final['video_id'] == 'tt1:1:2'
    assert final['timeOffset'] == 1 and final['timeWatched'] == 0 and final['flaggedWatched'] == 0
    # The 2 s -> 95 s jump happened in no wall-clock time: a seek, not 93 s watched.
    assert final['overallTimeWatched'] < 5000


def test_a_failed_playback_does_not_advance_the_record():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        _play_through(env, player, [2.0, 95.0])
        player.onPlayBackError()
    final = api.datastore_put_calls[-1][2][0]['state']
    assert final['video_id'] == 'tt1:1:1'
    assert final['timeOffset'] == 95000


def test_a_stop_in_the_credits_without_any_forward_progress_does_not_advance():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=95000)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        _play_through(env, player, [95.0, 95.0])
        player.onPlayBackStopped()
    final = api.datastore_put_calls[-1][2][0]['state']
    assert final['video_id'] == 'tt1:1:1'
    assert final['timeOffset'] == 95000


# --- review of the 0.71 parity: elapsed time, dismissal order, finished row --


class _StatefulAPI(_FakeProgressAPI):
    """An account that keeps what was put: the next read returns it."""

    def datastore_put(self, auth_key, changes, collection='libraryItem'):
        super().datastore_put(auth_key, changes, collection)
        self._datastore_get_result = [changes[0]]


class _Clock:
    """Swaps the service's `datetime` module for one whose `now()` is
    scripted, starting at the real time (the context's `started_at` is real)."""

    def __init__(self, monkeypatch):
        import types
        self.now = datetime.datetime.now(datetime.timezone.utc)
        clock = self

        class _Datetime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.now

        monkeypatch.setattr(service_runner, 'datetime', types.SimpleNamespace(
            datetime=_Datetime, timezone=datetime.timezone, timedelta=datetime.timedelta))

    def advance(self, seconds):
        self.now += datetime.timedelta(seconds=seconds)


def test_watched_time_of_a_failed_push_is_carried_into_the_next_successful_one(monkeypatch):
    """t0 reaches the account, t90 does not, t180 does: the t180 delta spans
    180 s of position and must be measured against 180 s of wall clock (the
    last point the account has), not the 90 s since the failed push."""
    clock = _Clock(monkeypatch)
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'])
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _StatefulAPI(datastore_get_result=[_account_record(timeOffset=0, duration=1_000_000)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_total_time = 1000.0
        env.player_get_time = 100.0
        player.sample_if_playing()  # t0
        clock.advance(90)
        env.player_get_time = 190.0
        api._datastore_put_error = RuntimeError('network down')
        player.sample_if_playing()  # t90: fails
        api._datastore_put_error = None
        clock.advance(90)
        env.player_get_time = 280.0
        player.sample_if_playing()  # t180
    state = api.datastore_put_calls[-1][2][0]['state']
    assert len(api.datastore_put_calls) == 3
    assert state['timeOffset'] == 280000
    assert state['timeWatched'] == 180000


def test_a_push_queued_before_a_dismissal_is_dropped_after_it(monkeypatch):
    context = _series_context(video_ids=['tt1:1:1'])
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=0)])
    spawner = _ManualSpawner()
    with _progress_player_env(store, api, sync_enabled=True, spawn_fn=spawner) as (env, player, logs):
        player.onAVStarted()
        _tick_while_playing(env, player, position=50.0)
        # Home dismisses the title (and rewinds the account) before the worker runs.
        store.dismissals[('series', 'tt1')] = '2999-01-01T00:00:00Z'
        spawner.targets[0]()
    assert api.datastore_get_calls == [] and api.datastore_put_calls == []


def test_a_sample_taken_after_a_dismissal_is_still_pushed(monkeypatch):
    context = _series_context(video_ids=['tt1:1:1'])
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    store.dismissals[('series', 'tt1')] = '2000-01-01T00:00:00Z'
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=0)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        _tick_while_playing(env, player, position=50.0)
    assert len(api.datastore_put_calls) == 1


def _stop_at(env, player, position, total=100.0):
    _play_through(env, player, [2.0, position], total=total)
    env.player_is_playing = False
    player.onPlayBackStopped()


def test_a_finishing_push_settles_the_local_row_so_home_does_not_resume_it():
    """Stopped at 92%: past the credits, so the account moves to the next
    episode, but this device's row (92%) would still be offered as Resume."""
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _StatefulAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        _stop_at(env, player, 92.0)
    assert api.datastore_put_calls[-1][2][0]['state']['video_id'] == 'tt1:1:2'
    row = store.progress_rows[('series', 'tt1', 'tt1:1:1')]
    assert row['position_ms'] == row['duration_ms'] == 100000


def test_a_failed_push_leaves_the_local_row_as_played():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _StatefulAPI(datastore_get_result=[_account_record(timeOffset=1000)],
                       datastore_put_error=RuntimeError('network down'))
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        _stop_at(env, player, 92.0)
    assert store.progress_rows[('series', 'tt1', 'tt1:1:1')]['position_ms'] == 92000


def test_a_stop_before_the_credits_leaves_the_local_row_as_played():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _StatefulAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        _stop_at(env, player, 60.0)
    assert store.progress_rows[('series', 'tt1', 'tt1:1:1')]['position_ms'] == 60000


def test_newer_local_playback_is_not_overwritten_by_the_finishing_push():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _StatefulAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    spawner = _ManualSpawner()
    with _progress_player_env(store, api, sync_enabled=True, spawn_fn=spawner) as (env, player, logs):
        player.onAVStarted()
        _stop_at(env, player, 92.0)
        # The episode was played again (here or through a pull) before the worker ran.
        store.progress_rows[('series', 'tt1', 'tt1:1:1')] = {
            'position_ms': 5000, 'duration_ms': 100000, 'updated_at': '2999-01-01T00:00:00Z'}
        spawner.targets[0]()
    assert store.progress_rows[('series', 'tt1', 'tt1:1:1')]['position_ms'] == 5000


# --- playback speed in the watched-time cap ----------------------------------


@pytest.mark.parametrize("label, expected", [
    ("1.00", 1.0), ("1.50", 1.5), ("2", 2.0), ("0.00", 1.0), ("-2.00", 1.0), ("0.75", 1.0),
    ("", 1.0), (None, 1.0), ("fast", 1.0), ("nan", 1.0), ("inf", 1.0), ("64.00", 32.0),
])
def test_parse_play_speed_never_goes_below_one_or_above_the_ceiling(label, expected):
    assert service_runner.parse_play_speed(label) == expected


def _two_pushes_90s_apart(monkeypatch, speeds, jump_s):
    """Pushes at t0 and t90 s; the position moves `jump_s` between them and
    the play-speed label reads each of `speeds` on the ticks in between."""
    clock = _Clock(monkeypatch)
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'])
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _StatefulAPI(datastore_get_result=[_account_record(timeOffset=0, duration=1_000_000)])
    with _progress_player_env(store, api, sync_enabled=True) as (env, player, logs):
        player.onAVStarted()
        env.player_is_playing = True
        env.player_get_total_time = 1000.0
        env.player_get_time = 100.0
        player.sample_if_playing()  # t0
        for label in speeds:
            clock.advance(30)
            env.info_labels['Player.PlaySpeed'] = label
            env.player_get_time += jump_s / len(speeds)
            player.sample_if_playing()
    return api.datastore_put_calls, player


def test_a_tempo_interval_counts_fully(monkeypatch):
    # 135 s of position in 90 s of clock: only possible at 1.5x.
    puts, _ = _two_pushes_90s_apart(monkeypatch, ['1.50', '1.50', '1.50'], jump_s=135)
    assert puts[-1][2][0]['state']['timeWatched'] == 135000


def test_a_seek_at_normal_speed_still_counts_nothing(monkeypatch):
    puts, _ = _two_pushes_90s_apart(monkeypatch, ['1.00', '1.00', '1.00'], jump_s=135)
    assert puts[-1][2][0]['state']['timeWatched'] == 0


def test_a_brief_fast_forward_between_pushes_widens_the_cap(monkeypatch):
    """Not the pushing tick: the speed is sampled on every tick."""
    puts, _ = _two_pushes_90s_apart(monkeypatch, ['1.00', '4.00', '1.00'], jump_s=150)
    assert puts[-1][2][0]['state']['timeWatched'] == 150000


def test_the_speed_is_forgotten_once_a_push_landed(monkeypatch):
    puts, player = _two_pushes_90s_apart(monkeypatch, ['1.50', '1.50', '1.50'], jump_s=135)
    assert player._push_mark._speeds == []
    assert len(puts) == 2


def _aged_context(seconds, play_url='https://a.example/v.mp4'):
    started = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds)
    return dict(_CONTEXT, started_at=started.strftime('%Y-%m-%dT%H:%M:%SZ'), play_url=play_url)


def test_onavstarted_accepts_a_slow_open_of_the_file_the_context_names():
    store = _FakeProgressStore(now_playing=_aged_context(90), resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.getPlayingFile = lambda: 'https://a.example/v.mp4|User-Agent=x'
        player.onAVStarted()
    assert env.player_seek_calls == [45.0]


def test_onavstarted_rejects_an_old_context_for_an_unrelated_file():
    store = _FakeProgressStore(now_playing=_aged_context(90), resume_offset_ms=45000)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.getPlayingFile = lambda: 'https://a.example/other.mp4'
        player.onAVStarted()
    assert env.player_seek_calls == []
    assert store.get_now_playing() is None


def test_onavstarted_rejects_a_context_past_the_matched_limit_even_for_the_same_file():
    store = _FakeProgressStore(
        now_playing=_aged_context(service_runner.MAX_MATCHED_STARTUP_AGE_SECONDS + 30), resume_offset_ms=45000,
    )
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False) as (env, player, logs):
        player.getPlayingFile = lambda: 'https://a.example/v.mp4'
        player.onAVStarted()
    assert env.player_seek_calls == []


# ===========================================================================
# Skip segments: the SkipController wired into the progress player
# ===========================================================================


class _FakeSkip:
    """The `SkipController` surface the progress player drives."""

    def __init__(self, outro_start_ms=None, fast=False):
        self.calls = []
        self._outro = outro_start_ms
        self._fast = fast
        self._active = False

    def begin(self, context, duration_s):
        self.calls.append(('begin', context['id'], duration_s))
        self._active = True

    def end(self):
        self.calls.append(('end',))
        self._active = False

    def hide_overlay(self):
        self.calls.append(('hide',))

    def active(self):
        return self._active

    def tick(self, position_s, seek, countdown_armed=False, fullscreen=True):
        self.calls.append(('tick', position_s, countdown_armed, fullscreen))
        seek(99.0)

    def outro_start_ms(self):
        return self._outro

    def wants_fast_poll(self):
        return self._fast


def test_skip_controller_follows_the_playback_lifecycle():
    skip = _FakeSkip()
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False, skip=skip) as (env, player, _logs):
        env.player_get_total_time = 100.0
        env.player_is_playing = True
        player.onAVStarted()
        env.player_get_time = 12.0
        player.sample_if_playing()
        player.onPlayBackEnded()
        assert player.wants_fast_poll() is False
        skip._fast = True
        assert player.wants_fast_poll() is True
        player.close_overlay()
    assert skip.calls[0] == ('begin', 'tt1', 100.0)
    assert [call[:2] for call in skip.calls if call[0] == 'tick'] == [('tick', 12.0)]
    assert skip.calls[-1] == ('end',) and skip.calls.count(('end',)) >= 2


def test_skip_seek_goes_through_the_player(monkeypatch):
    skip = _FakeSkip()
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False, skip=skip) as (env, player, _logs):
        seeks = []
        monkeypatch.setattr(type(player), 'seekTime', lambda self, seconds: seeks.append(seconds), raising=False)
        env.player_get_total_time = 100.0
        env.player_is_playing = True
        player.onAVStarted()
        player.sample_if_playing()
    assert seeks == [99.0]


def test_overlay_is_hidden_when_kodi_stops_playing_but_the_segments_survive_for_the_final_push():
    skip = _FakeSkip()
    store = _FakeProgressStore(now_playing=_CONTEXT)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False, skip=skip) as (env, player, _logs):
        env.player_get_total_time = 100.0
        env.player_is_playing = True
        player.onAVStarted()
        env.player_is_playing = False
        player.sample_if_playing()
    assert ('hide',) in skip.calls and ('end',) not in skip.calls


def test_live_playback_does_not_start_skip_segments():
    skip = _FakeSkip()
    context = dict(_CONTEXT, live=True)
    store = _FakeProgressStore(now_playing=context)
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False, skip=skip) as (_env, player, _logs):
        player.onAVStarted()
    assert not any(call[0] == 'begin' for call in skip.calls)


def test_known_credits_start_finishes_an_episode_stopped_there_even_below_the_ratio():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True, skip=_FakeSkip(outro_start_ms=70000)) as (env, player, _):
        player.onAVStarted()
        _play_through(env, player, [2.0, 68.0])  # 68 s of 100 s: under 0.9, within 3 s of the credits
        player.onPlayBackStopped()
    final = api.datastore_put_calls[-1][2][0]['state']
    assert final['video_id'] == 'tt1:1:2' and final['timeOffset'] == 1


def test_without_a_known_credits_start_the_same_stop_is_not_finished():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True, skip=_FakeSkip(outro_start_ms=None)) as (env, player, _):
        player.onAVStarted()
        _play_through(env, player, [2.0, 68.0])
        player.onPlayBackStopped()
    final = api.datastore_put_calls[-1][2][0]['state']
    assert final['video_id'] == 'tt1:1:1'


def test_the_plugins_credits_start_marks_watched_without_the_services_own_lookup():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2', outro_start_ms=70000)
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True, skip=_FakeSkip(outro_start_ms=None)) as (env, player, _):
        player.onAVStarted()
        _play_through(env, player, [2.0, 68.0])
        player.onPlayBackStopped()
    final = api.datastore_put_calls[-1][2][0]['state']
    assert final['video_id'] == 'tt1:1:2' and final['timeOffset'] == 1


def test_the_contexts_credits_start_wins_over_the_services_own():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2', outro_start_ms=99000)
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    with _progress_player_env(store, api, sync_enabled=True, skip=_FakeSkip(outro_start_ms=70000)) as (env, player, _):
        player.onAVStarted()
        _play_through(env, player, [2.0, 68.0])
        player.onPlayBackStopped()
    assert api.datastore_put_calls[-1][2][0]['state']['video_id'] == 'tt1:1:1'


@pytest.mark.parametrize('bad', [True, 'x', -5, float('nan'), None, 10 ** 12])
def test_a_malformed_context_credits_start_is_ignored(bad):
    assert service_runner._context_outro_ms({'outro_start_ms': bad}) is None
    assert service_runner._context_outro_ms({}) is None
    assert service_runner._context_outro_ms({'outro_start_ms': 70000.9}) == 70000


def test_the_countdown_promise_in_the_context_reaches_the_skip_controller():
    context = _series_context(outro_countdown=True)
    store = _FakeProgressStore(now_playing=context)
    skip = _FakeSkip()
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False, skip=skip) as (env, player, _):
        player.onAVStarted()
        _play_through(env, player, [2.0])
    ticks = [call for call in skip.calls if call[0] == 'tick']
    assert ticks and ticks[-1][2] is True and isinstance(ticks[-1][3], bool)


def test_the_finished_episode_is_flushed_when_the_next_context_is_already_written():
    context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2', outro_start_ms=70000)
    store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
    api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
    skip = _FakeSkip()
    with _progress_player_env(store, api, sync_enabled=True, skip=skip) as (env, player, _):
        player.onAVStarted()
        _play_through(env, player, [2.0, 69.0])
        # The hand-off: the plugin stops the player and writes the next episode's context at once.
        store.set_now_playing(_series_context(video_id='tt1:1:2', started_at='2099-01-01T00:00:00Z'))
        player.onPlayBackEnded()
    final = api.datastore_put_calls[-1][2][0]['state']
    assert final['video_id'] == 'tt1:1:2' and final['timeOffset'] == 1
    assert store.get_now_playing()['video_id'] == 'tt1:1:2'     # the newcomer's context is untouched


def test_a_terminal_callback_without_an_accepted_playback_leaves_the_skip_session_alone():
    store = _FakeProgressStore(now_playing=None)
    skip = _FakeSkip()
    with _progress_player_env(store, _FakeProgressAPI(), sync_enabled=False, skip=skip) as (_env, player, _):
        player.onPlayBackStopped()
    assert ('end',) not in skip.calls


def test_the_final_push_logs_once_whether_the_trusted_outro_or_the_ratio_finished_the_episode():
    def final_logs(outro_ms, positions):
        context = _series_context(video_ids=['tt1:1:1', 'tt1:1:2'], next_video_id='tt1:1:2')
        store = _FakeProgressStore(now_playing=context, auth={'authKey': 'tok'})
        api = _FakeProgressAPI(datastore_get_result=[_account_record(timeOffset=1000)])
        with _progress_player_env(store, api, sync_enabled=True, skip=_FakeSkip(outro_start_ms=outro_ms)) as (env, player, logs):
            player.onAVStarted()
            _play_through(env, player, positions)
            player.onPlayBackStopped()
        return [message for _level, message in logs if message.startswith('watched:')]

    by_outro = final_logs(70000, [2.0, 68.0])
    assert len(by_outro) == 1 and 'outro' in by_outro[0] and '70.0' in by_outro[0]
    by_ratio = final_logs(None, [2.0, 95.0])
    assert len(by_ratio) == 1 and 'ratio' in by_ratio[0]
    assert final_logs(None, [2.0, 68.0]) == []      # not finished: nothing to say
