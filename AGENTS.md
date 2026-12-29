# Repository Guidelines

## Project Overview

Rivulet (`plugin.video.rivulet`) is a Kodi video addon implementing a **Stremio addon-protocol client**: it browses catalogs published by community Stremio addons, resolves streams, and plays them through an embedded or remote `rivulet-engine` streaming server. It ships its own 1920x1080 skin rather than drawing through the user's Kodi skin.

Two independently versioned artifacts live here: the addon (`addon.xml`) and the Kodi repository addon that delivers it (`repository.rivulet/addon.xml`). Each file's `version` attribute is the only place its version lives.

## Architecture & Data Flow

Three layers, and the dependency direction is **enforced by convention, not tooling** — respect it:

```
lib/stremio/   protocol + HTTP. Kodi-independent, pure Python.
lib/store.py   persistence. Kodi-independent.
lib/library.py playback-progress wire format, watched verdict. Kodi-independent, pure.
      |
      v
lib/ui/        every xbmc* import lives here (except service_runner.py)
      |
      v
default.py (plugin)   service.py (xbmc.service)
```

**The Kodi-independence rule is real and load-bearing.** `lib/stremio/*`, `lib/store.py`, `lib/library.py`, `lib/serverbin.py`, `lib/logrotate.py`, `lib/scrobble.py`, `lib/ui/urlutil.py`, `lib/ui/playbackmeta.py` and `lib/homelayout.py` contain **zero** `xbmc*` imports, which is what makes them unit-testable without stubs. `lib/stremio/subtitles.py:92-96` documents a constant duplicated rather than imported specifically to preserve this. Never add an `xbmc` import to those modules to save a few lines.

**Plugin flow.** Kodi invokes `default.py`, a bootstrap that only fixes `sys.path` and calls `lib/ui/entry.py:run(sys.argv)` (the body lives there so it is importable under test and the add-on checker's 15-line entry-point limit holds; keep `default.py` that small). A bare launch opens Home from there; every other action goes to `lib/ui/router.py:run()`, which reads `action` from the query string (`params.get('action', 'home')`) and dispatches. Handlers lazily import `views`/`player` **inside closures** so an unrelated action never pays their import cost — a measured startup optimization, not an accident.

Browsing: `lib/ui/views.py` fans a request across installed addons -> `lib/stremio/addons.py` (`iter_catalogs`, `AddonClient`) -> metadata cached via `lib/ui/metacache.py` -> rendered by a window in `lib/ui/` (`infowindow.py` coverflow, `detailwindow.py` detail, `streamswindow.py` source list); the title pages (`detailwindow.py`, `streamswindow.py`) show a row of clickable Genres/Cast/Directors/Writers chips built by `lib/ui/creditsrow.py`, whose click goes through `infowindow.open_credit_link()`, the dispatch the "Cast & crew" picker shares -> `lib/ui/player.py` resolves a playable URL through the streaming server and hands it to `xbmc.Player`.

**Service flow.** `service.py` -> `lib/service_runner.py:main()` supervises the `rivulet-engine` subprocess for the whole Kodi session: probes for a listening server, falls back to an external one, downloads the binary via `lib/serverbin.py` when missing, and syncs playback progress to the Stremio API. It is the only long-lived process and the most complex function in the codebase (radon E-33) — weigh any refactor of it against the shutdown path specifically.

The supervision loop sleeps through `Supervisor._sleep()`, which slices `waitForAbort()` into 1 s steps (`SLEEP_SLICE_SECONDS`) and returns early on a pending settings change (`restart_requested` / `wake_requested`): `onSettingsChanged` only runs inside `waitForAbort` and cannot end it, so a single long wait (300 s while `unsupported_platform` is latched) would hold the change. While a Rivulet playback is accepted the sleep is capped at `PLAYBACK_SAMPLE_INTERVAL` (2 s). Tests that script `waitForAbort` one call per interval set `SLEEP_SLICE_SECONDS` to infinity. `Supervisor.shutdown()` drains the final progress push BEFORE the blocking engine stop: Kodi gives a script 5 s (`PYTHON_SCRIPT_TIMEOUT`) and then injects SystemExit, daemon threads included. Use `System.AddonIsEnabled`, never `System.HasAddon`, to decide whether another add-on is usable (HasAddon is true for a disabled add-on; `xbmcaddon.Addon(id)` then raises). Builtin arguments that hold paths (`RunScript`) are double-quoted and backslash-escaped, since Kodi's `SplitParams` splits on commas outside quotes.

**Counted strings must be count-neutral.** These `.po` files carry no plural-form machinery: the code picks between a singular id and a non-singular one, which is wrong for Polish, Russian, Arabic and Turkish at most values. Write `Label: %d` constructions rather than inflecting the counted noun, and do not build plural selection. Any `%`-formatted id that production code formats must also be registered in `tests/kodistubs/fakes.py`'s `_DEFAULT_LOCALIZED`, or the fake returns a placeholder-free `STR<id>` and `L(id) % n` raises `TypeError` under test.

**Fan-out is bounded per call site, deliberately.** `lib/ui/views.py:38` sets `_MAX_ADDON_WORKERS = 8`; `lib/ui/streamswindow.py:103`, `lib/ui/searchwindow.py` (`_MAX_SEARCH_WORKERS`) and `lib/stremio/subtitles.py:92` each carry their *own* local copy. `streamswindow.py:103-107` explains why: every fan-out point bounds its own pool because this runs on low-power ARM boxes. Do not "DRY" these into one shared constant. `run_query()` merges its answers in catalog order, never arrival order, so which copy of a duplicate title wins does not depend on request speed.

## Key Directories

| Path | Purpose |
|---|---|
| `lib/stremio/` | Protocol client: `addons.py` (manifests, catalogs, fan-out), `addoncatalogs.py` (the `addon_catalog` resource: collapsed per id, pooled, TTL-cached), `api.py` (account sync), `contentrating.py` (adult heuristic), `fanout.py` (`map_bounded()`: ordered, bounded daemon-thread map for this layer; never `ThreadPoolExecutor`), `jsonfile.py` (atomic write and tolerant read for the disposable JSON caches; `lib/store.py` keeps its own fsyncing writer), `server.py` (streaming server), `streaminfo.py` (quality/seeder/cache decoration + source filtering), `subtitles.py`, `metalinks.py` |
| `lib/ui/` | Windows, dialogs, routing, playback. All Kodi API contact lives here, except `lib/service_runner.py` |
| `resources/skins/Default/1080i/` | 13 window XMLs, authored at 1920x1080 |
| `resources/language/resource.language.*/` | 14 locales, `strings.po` |
| `tests/kodistubs/` | Fake `xbmc*` modules; the reason the suite runs off-Kodi |
| `repository.rivulet/` | The Kodi repository addon, versioned independently. Its index/zip digests (`addons.xml.sha256`, `<zip>.sha256`, verified by Kodi through `<checksum verify="sha256">` + `<hashes>sha256</hashes>`) are written by `.github/workflows/repo.yml`; the `.md5` stays for repository add-ons older than 1.0.3 |
| `CHANGELOG.md` | Full release history. Not shipped (`build.yml`/`repo.yml` archive explicit paths); `addon.xml` `<news>` keeps only the current release |
| `artwork/` | Source SVGs and screenshot masters; excluded from the shipped zip |
| `site/` | Project page deployed to `gh-pages` by `.github/workflows/repo.yml` |
| `.agents/skills/` | Agent skills (Agent Skills layout: `<name>/SKILL.md` + `references/`) with the Kodi 19-22 specs, sourced from Kodi's code: `kodi-settings-xml`, `kodi-advancedsettings`, `kodi-addon-structure`, `kodi-skin-windowxml`. Not shipped |

## Development Commands

**Prefer the uv invocations — they need no local setup and are what these gates were last verified with:**

```bash
uvx --with-requirements requirements-dev.txt pytest tests/ -q          # all pass; well under a minute
uvx --with-requirements requirements-dev.txt ruff check lib tests
uvx --with-requirements requirements-dev.txt mypy
uvx --with-requirements requirements-dev.txt vulture                    # dead code; exits 0
uvx --with-requirements requirements-dev.txt pylint lib default.py service.py   # duplicate code; exits 0
uvx --with-requirements requirements-dev.txt pytest tests/ --cov --cov-report=term-missing
```

`vulture` and `pylint` read their settings from `pyproject.toml` (`[tool.vulture]`, `[tool.pylint.*]`), which is why the commands carry no flags; both run in CI's `lint-type` job. See "Dead code and duplication" under Code Conventions for what they check and how to make a legitimate exception.

The `Makefile` wraps the same gates for a provisioned venv:

```bash
make venv        # python3 -m venv .venv + pip install -r requirements-dev.txt
make test        # pytest tests/
make cov         # pytest tests/ --cov --cov-report=term-missing
make lint        # ruff check lib tests
make typecheck   # mypy
make deadcode    # vulture
make dupes       # pylint lib default.py service.py (duplicate-code only)
make check       # lint + typecheck + deadcode + dupes + test
make parallel    # pytest -n auto
```

**Trap:** the Makefile switches to `.venv/bin/python` as soon as that file *exists*, whether or not the requirements were installed into it. A half-provisioned `.venv` makes `make lint` fail with `No module named ruff` — which looks like a missing tool, not a missing venv. Fix with `make venv`, or use the uv commands above.

**Never run `make format`.** It runs `ruff format`, which would reformat **73 of 78 files** — the codebase is not ruff-format-clean and CI never checks formatting. Ruff is used as a *linter* only.

## Code Conventions & Common Patterns

**Docstrings carry the reasoning.** This codebase documents *why*, at length, including the measurement or bug that motivated the code. Match it. When you remove a workaround, you are deleting an explanation — read it first. Comments citing a past failure (`lib/store.py:40-52`, `.github/workflows/repo.yml:15-21`) are load-bearing.

**Dead code and duplication are gated.** Both checks run in CI (`lint-type`) and must exit 0. Every exception needs a reason written next to it; an entry without one is not a legitimate exception.
- *Dead code* (`vulture`, `[tool.vulture]` in `pyproject.toml`, confidence 60): scans `lib`, `default.py`, `service.py`. Code that only tests reach is dead: delete it with the tests that only exercise it, and move test-only helpers into `tests/`. The vendored ports (`lib/qrcodegen.py`, `lib/stremio/lzstring.py`) are excluded, never edited. Callbacks Kodi or the stdlib invoke by name (`onInit`, `onClick`, `onAction`, `onPlayBack*`, the `http.server` hooks in `lib/pairing.py`, ...) go in `ignore_names`, grouped and commented by caller. A specific use vulture cannot see (a name dispatched by string, as `lib/ui/router.py` does with `getattr(views, name)`; a ctypes struct field; a reset hook `tests/conftest.py`'s `_fresh_process_state` calls) goes in `vulture_whitelist.py`, one line each, with a comment saying who reaches it. That file sits at the repo root, so the shipped zip (which archives only `addon.xml`, `default.py`, `service.py`, `resources`, `lib`, `LICENSE`) never carries it.
- *Duplication* (`pylint`, duplicate-code only, `[tool.pylint.*]`): six or more matching lines across `lib`, `default.py` and `service.py`, ignoring imports, docstrings and comments, fail. Extract a helper in the right layer (`lib.logrotate` for both engine supervisors, `lib.stremio.jsonfile` for the disposable JSON caches, `lib.stremio.addons.iter_manifests`, `lib.ui.uicommon.close_quietly` and the catalog-paging helpers are the models), never by adding an `xbmc` import to a Kodi-independent module. A copy kept on purpose (Kodi independence, the per-call-site fan-out bounds, two protocol shapes that only look alike) takes a file-level `# pylint: disable=duplicate-code` with the reason on the same or the preceding line. Keep these rare.

**Kodi compatibility funnel.** `lib/ui/compat.py` is the single place that abstracts Kodi 19 vs 20+:
- `L(string_id)` (`compat.py:26`) for every user-visible string — never a literal.
- `log(msg, level=xbmc.LOGDEBUG)` (`compat.py:54`), prefixed automatically.
- `setting_bool(key, default)` / `setting_int(key, default, minimum=None)` (`compat.py:64,79`) parse the **raw `getSetting()` string on purpose** — `getSettingBool()` was observed misbehaving live. Do not "simplify" these to the typed API.

**Error handling.** Typed exceptions per domain (`AddonError`, `DownloadError`, `UnsupportedPlatformError`); `B904` (`raise ... from exc`) is intentionally disabled for `lib/*` in `pyproject.toml` `[tool.ruff.lint.per-file-ignores]`. URLs are never logged raw — use `safe_url_for_log()` from `lib/stremio/addons.py`. **An HTTP 200 can still be a failure:** AIOStreams answers a failing catalog/meta request with one synthetic `aiostreamserror.<json>` meta (`is_error_meta()`); `AddonClient.catalog()`/`meta()` turn it into an `AddonError` (category `addon reported error (HTTP nnn)`) so every `except AddonError` site reports it — left alone it surfaced as a "1 results" coverflow whose only title was the error. Errors raised while a response body streams are converted too; never let a bare `requests` exception escape `AddonClient`.

**String formatting is printf-style.** `UP031` is globally ignored (`pyproject.toml` `[tool.ruff.lint]`); ~198 sites use `"%s" %`. Consistent with the 3.8 floor. Do not modernize them.

**State and persistence** (`lib/store.py`) — JSON files under the addon's `addon_data` dir: `addons`, `auth`, `search_history` (15 entries), `now_playing`, `resume_offset`, `progress` (500 entries, 180-day sweep, daily), `progress_dismissed` (titles removed from Continue, so the library pull cannot restore them), `library` (a slim copy of the account's library records, 2000 newest kept; written only by the service's library pull, deleted when signed out, on another sign-in or with `sync_progress` off), `last_videos` (latest episodes of library series from the addons' `lastVideosIds` catalogs, refreshed every 6 h by the same pull and deleted with `library`; Home's Continue reads it for new episodes, `lib/stremio/lastvideos.py`), `recent_channels` (the last 10 live channels watched on this device, newest first, written by the service only while the account is not syncing progress: signed out or `sync_progress` off), `last_version`, `home_layout`.
- Reads distinguish *missing* (seed/empty), *unreadable* (an `OSError` other than not-found: never write over it) and *corrupt* (kept as `<name>.corrupt` before the default replaces it). `_atomic_write` fsyncs and retries `os.replace` on `PermissionError`.
- `update_addons()` (`store.py:977`) is the **only** compare-and-swap path, because Kodi runs `default.py` as concurrent OS processes. It deliberately bypasses the read cache — it must see current on-disk bytes.
- Everything else is plain read-modify-write, with the rationale at `store.py:43-53` (a lost search-history or progress entry is low-stakes).
- No `fcntl`/`msvcrt`: the addon runs on Linux, Windows, Android and macOS.
- `_cached_read()` memoizes on an `os.stat()` fingerprint; its key set is a closed ten paths (`addons`, `auth`, `search_history`, `now_playing`, `resume_offset`, `last_version`, `progress`, `library`, `last_videos`, `recent_channels`; `home_layout` is deliberately read fresh, outside it), so its missing size cap is safe. Making that key set data-controlled would not be.

**Live channels** (`lib/livetv.py`, `lib/library.py`, mirroring stremio-core 0.71.2 (`5cddc90a`) `player.rs`/`update_library.rs`/`live_tv_continue_watching.rs`).
- Live means `type == "tv"` or `behaviorHints.isLive` (`livetv.is_live`); `build_library_item` records `isLive` for such an item and leaves `posterShape` out when the add-on gave none (a null does not parse in core).
- A live item is never Continue, never has local progress or a resume prompt, and is never watched: `progress_from_library_item` returns `None` for it, `lib/ui/player.py` marks the now-playing context `live: True`, and the service's `_flush_live` writes no `progress` and sends no watched.
- What playback records is `lastWatched`: `library.merge_live_playback` (`timeOffset` 0, `video_id` = channel id, nothing else touched) is pushed on the usual cadence even with duration 0; without account sync the channel goes to `recent_channels.json` instead. `library.recent_live_records` (library path) and `Store.get_recent_channels` (local path) feed the Recent channels row; dismissing one is `library.rewind_live` (`lastWatched` null, `timeOffset` 0) or `Store.remove_recent_channel`.
- `iptv_epg` (XMLTV guide URLs) is forwarded as `RIVULET_IPTV_EPG` and is part of `iptv.playlists_stamp`, which stays equal to the playlists-only hash while it is empty.

**Account library writes and the watched check.**
- Every write to the account library goes through `lib.ui.libraryaction.push_write()`: the cancellable `put_library_item`, the failure toast, and on success the pending-write note (`note_library_write`, overlaid on later reads by `apply_library_writes`) and `home.mark_library_dirty()`. A new write site calls it; it never pairs those steps itself.
- **Playback merge follows stremio-core 0.71.2** (`5cddc90a`; `library.merge_playback` documents each step and its deviations). A final push (stop/end/video change) of a playback that progressed, did not fail and ended past 90% of its duration (`CREDITS_THRESHOLD_COEF`; judged on the final sample, `library.credits_reached`, never on the retained `timeOffset`) zeroes `timeOffset` and, for a series with a next video, advances the record to it with `timeOffset = 1` (`advance_to_video`; `progress_from_library_item` skips that 1 ms marker). The service gets the series' ids and the next video from the now-playing context (`video_ids`, `next_video_id`, written by `lib.ui.player`). Watched time per sample is capped by the wall-clock time since the last push that REACHED the account (`_PersistedMark`; a failed push does not move it), times the fastest play speed seen since then (`Player.PlaySpeed`, sampled on every tick, clamped to 1..32), so a seek is not time watched; the 70% flag also sets the episode's `state.watched` bit (only when the ids are known, the codec trusts the string and the list keeps every mark already in it; otherwise the stored string stays byte-for-byte). A push that finished the episode also marks this device's local progress row finished, unless a newer row exists. Dismissing a title from Continue while signed in removes the local row first (`Store.remove_progress_title`), then rewinds the account record (`libraryaction.dismiss_continue`); the service drops a push whose sample predates the title's dismissal. The binge next-stream fallback (best-ranked stream when no `bingeGroup` matches) is a deliberate Kodi choice: upstream only auto-plays a group match.
- "Is this watched?" has one answer: `lib.library` (`item_watched`, `timesWatched > 0` as stremio-core's `LibraryItem::watched()`; `watched_title_ids`; `episode_ticked`). `lib.ui.watchmarks` only caches the set for a paint, built from the `library` store file plus pending writes, any live read Home made (newer record wins) and local progress. With no `library` file yet, account checks wait for the first pull. Player and Continue resume bands (`RESUME_*_PERCENT`) are a separate decision.

**Dependency injection.** `lib/ui/dependencies.py` exposes lazy singletons (`get_store()`, `get_client()`) injected into windows; windows do not construct their own.

**Window infrastructure.** `lib/ui/uicommon.py` provides the modal stack (`_MODAL_WINDOW_STACK`), `BaseWindow`, and `BACK_ACTIONS = frozenset({9, 10, 92})` (`uicommon.py:74`). `close_windows_for_playback()` must force-close the stack before playback and reopen after.

**UI phases.** A session is addon -> player -> addon (`uicommon.py` "UI phases"). `close_windows_for_playback()` starts the *player* phase (every screen ignores input via `@gated_input`, which `ModalStackWindow.__init_subclass__` enforces on every input callback; `lib/ui/entry.py` (called by `default.py`) decides a bare launch via `launch_action()`: it ignores Kodi's re-run of the plugin root when playback stops, and a launch while the video still plays posts a show request instead of opening a second Home - issue #73); `streamswindow._wait_for_playback_end()` ends it after Kodi's stop/end/error callback, which fires after `CVideoPlayer::CloseFile()` returned (`isPlaying()` is False seconds earlier), or early on that show request, reopening the picker over the running video. `open_home()` holds a `UiHeartbeat` (Window(10000) stamp + daemon thread) so a killed interpreter can never lock the user out. Never call `Player.getTime()`/`getTotalTime()` from a stop/end/error callback: Kodi logs `EXCEPTION: Kodi is not playing any media file` even when caught.

**Never write to a Kodi-derived class after creation.** Kodi 22 builds its bindings with stock SWIG `-builtin` (xbmc/xbmc#28958): the `SwigPyObjectType` metatype, inherited by every subclass of an `xbmcgui`/`xbmc` type, rejects any class-level `setattr`/`delattr` (`cannot modify read-only attribute`). Patching `BaseWindow` this way broke every window import (issue #64). Decorate in the class body instead. The fake `WindowXML` (`tests/kodistubs/modules.py:SwigPyObjectType`) enforces this for writes from `lib.*`.

**Home's `ListItem`s are freed by `home.release_items()`, never by interpreter teardown.** A Python `ListItem` shares its native item with the list control; whichever owner dies last runs `CGUIListItem::~CGUIListItem` -> `CGUIControlLookup::RemoveLookup()`, which walks the item's layout into the window's control tree. Freed after the window is gone (Kodi's `CPythonInvoker::onExecutionDone` sweeping the interpreter) that is a SIGSEGV in `__dynamic_cast`. So `homewindow.open_home()` calls `release_items(win)` after the final `doModal()` return: workers stopped and joined, every Python reference dropped (rows, tab snapshots, the focused library item), list controls reset, cycles collected, all while the controls still exist. Rules that keep it true: `ListItem`s are made on the GUI thread only (loaders return plain records, `_attach_items` builds items); worker threads get a `weakref` to the window and plain data, never a row state or an item; no module global holds a window (`posterwarm._target` is a weakref). `HomeWindow.close()` must not release: it also runs for the playback force-close, after which Home reopens and needs its rows. `tests/test_home_teardown.py` checks all of this.

**One `Addon` object per interpreter is stale by design.** Every legacy `xbmcaddon.Addon()` is its own CAddon and a save reloads only the FIRST one registered for the id (the service's), so a long-lived `Addon` in Home never sees a key paired by a `RunPlugin` interpreter, and its next Settings OK (`SaveAndClose` writes the whole state) would overwrite it; Kodi 19 also keeps cancelled Settings edits in the opening object. UI code therefore uses `lib.ui.compat.ADDON`, a plain-Python `AddonProxy` (not a SWIG subclass) that swaps in a fresh `Addon()` when the userdata settings.xml fingerprint (mtime_ns+size) changed and runs `openSettings()` on a throw-away instance. Never cache `xbmcaddon.Addon()` in another module-level global; use `compat.ADDON`. Also: `compat.set_resume_point` on Kodi 19 uses the ResumeTime/TotalTime properties and `compat.set_watched` replaces direct setInfo playcount/overlay.

**Localization.** Ids start at `#30000`; gaps are normal — never renumber, and allocate new ids above the current maximum in `resources/language/resource.language.en_gb/strings.po`, the source of truth. Adding a user-visible string means adding it to **all 14 locales**, with `msgctxt "#3XXXX"`. Skin XML reads them as `$ADDON[plugin.video.rivulet 30360]`; `$LOCALIZE[...]` reads Kodi's own catalog and renders blank (`tests/test_skin_xml.py` rejects it).

**Settings.** `resources/settings.xml`, ids are `<category>_<feature>` (`home_show_movies`, `server_enable`, `bt_listen_port`). `server_enable` is first in its category on purpose: Kodi otherwise opens Settings inside the `server_url` text box, trapping the arrow keys. Setting ids are what Kodi stores, so never rename one; categories and groups can be rearranged freely. Spec rules Kodi breaks silently, all enforced by `tests/test_settings_xml.py`: `help` is an attribute (a `<help>` child is ignored on Kodi 19-22) and every shown setting has one; integers need both `<minimum>` and `<maximum>` (a lone minimum validates nothing); a dependency naming an unknown id evaluates false; engine settings carry an `enable` dependency on `server_enable`; secrets use `<hidden>true</hidden>`. While the dialog is open, `setSetting()` reaches only its memory and Back discards it: an action whose only output is a setting (key pairing) takes `<close>true</close>`. `resources/advancedsettings.xml` is the Kodi 19/20 template, `advancedsettings_kodi21.xml` the 21+ one (Kodi 21 ignores `<cache>`; it lives in Settings > Services > Caching). The `kodi-settings-xml` and `kodi-advancedsettings` skills carry the full spec.

### Skin authoring traps

- **Kodi parses `<width>` once at skin load**; a control cannot size itself to its text. Prefer one flowing label over fixed-width chips — see `lib/ui/infowindow.py:141-145` for the bug that taught this.
- No `border-radius` or `box-shadow` exists in Kodi. A non-scrolling label that overflows its box is drawn truncated with `...` (`GUILabel`/`GUIFontTTF`), not clipped; inside a list/panel layout a `label` never wraps (`CGUIListLabel` ignores `wrapmultiline`, so the tag is rejected there), use a `textbox`.
- **Root group visibility is `!Window.IsActive(fullscreenvideo)`, never `!Player.HasVideo`.** `Player.HasVideo` is true for the whole life of a video, windowed or not, so a screen reopened over a running video (the #73 `LAUNCH_SHOW` path, Home opened during background playback) would be on the modal stack, taking input, and invisible. `tests/test_skin_xml.py` rejects it.
- **The font ladder is Estuary's.** An add-on cannot ship fonts; `GUIFontManager::GetFont` falls back to `font13` (30px) for any name the active skin lacks (Arctic Horizon 2 defines only `font13` of ours), so every caption renders at 30px there. Keep single-line `font10`/`font12` boxes at least 38px high with `aligny=center` (resize around the box centre), and size fixed boxes for the fallback.
- **A list control has one fixed item width, so a square card lives inside the poster cell.** Every poster `itemlayout`/`focusedlayout` (Home rows, Search, Showcase) holds the 2:3 controls gated on `String.IsEmpty(ListItem.Property(shape))` and a 200x200 twin (top 58, centred on the poster's 300 box; ring 216x216 at 50; reflection at 266) gated on the negation, art `keep`-fitted so a channel logo is never cropped. `playbackmeta.card_shape` sets `shape` (`posterShape: square`, or a live item with no shape); `tests/test_square_cards.py` checks every layout has both. Guide catalogs (`livetv.is_guide_catalog`) are filtered out in `addons.iter_catalogs`, the one catalog walk Home, Arrange lists, the picker and search share; `addons.guide_catalog_for` is how a channel row finds its now/next source.
- **`<aligny>` honours only `center`** (`GetAlignmentY`); `bottom` is silently top. Place the box with `top`/`height` instead.
- **Hidden focus targets are walked, not dead ends.** `CGUIWindow::OnMove` follows a hidden target's own `on*` for the same direction until a focusable control, target 0 or a revisit; give such controls an explicit `on*`.
- **The `Mono26` glyph trap.** Kodi's default skin maps every font except `Mono26` to NotoSans, and `Mono26` alone to NotoMono. `_SANS_ONLY = ↑ → ▲ ● ★` renders as **tofu** in a `Mono26` label; `_SAFE_ANYWHERE = ° · × – — • …` is fine in either. Any `Mono26` control that Python writes into must be registered in `_DECLARED_MONO_CONTROLS` (`tests/test_glyph_coverage.py:71`) or `test_python_populated_mono_controls_are_declared` fails. Note the failure mode: restyling a control's *font* breaks text that was fine for releases.
- **`<textcolor>` is resolved once per layout, not per list item.** Unlike `colordiffuse`, which Kodi re-evaluates per item, a `<textcolor>$INFO[ListItem.Property(...)]</textcolor>` inside an `itemlayout`/`focusedlayout` paints *every* visible row with whatever the current item resolved to, so the whole column changes colour as the selection moves. Nothing errors — it just looks wrong, which is how it shipped in the DL/CACHED column. Stack one fixed-colour label per state, each gated by a `<visible>` condition. `tests/test_skin_xml.py` rule 7 rejects any `$`-bound `<textcolor>`.
- **Same box + different font size needs an explicit `aligny=center` on both.** Kodi centres a label's text inside its own box, so two labels sharing a `<top>`/`<height>` but drawing at different point sizes do not share a baseline — the episode row's `Mono26` code rendered below the `font13` title beside it. `tests/test_skin_xml.py` rule 8 enforces this across the whole skin.

## Important Files

| Path | Why |
|---|---|
| `addon.xml` | **Single source of version truth** (Kodi reads it). Bumped only by a release PR; see Release below |
| `vulture_whitelist.py` | Uses of code that vulture cannot see, one commented line each; never shipped |
| `pyproject.toml` | ruff/mypy/pytest/coverage/vulture/pylint config only. It deliberately has no `[project]` table: the addon is not pip-installable and a second version there only went stale |
| `requirements-dev.txt` | Every floor is deliberate; comments explain the 3.8 leg and the `mypy<2.0` cap |
| `lib/ui/router.py` | Action dispatch; add new plugin actions here |
| `lib/ui/compat.py` | The only sanctioned path to Kodi APIs that differ by version |
| `lib/store.py` | All persistence, caps and the CAS path |
| `lib/service_runner.py` | Subprocess supervision; scrutinize the shutdown path |
| `tests/kodistubs/install.py` | Make a new module importable under test by adding it to the reload targets |
| `.coderabbit.yaml` | Review instructions, including the deliberate non-findings |

## Release

Never push a release straight to `main`; that bypasses the required checks (0.37.0 did).

1. Open a `release/X.Y.Z` PR titled `chore(release): X.Y.Z` (every PR title and commit subject follows Conventional Commits; the squash merge keeps the title) that bumps `version` in `addon.xml`, **replaces** the `<news>` text with this release's entry only (the add-on checker caps `<news>` at 1500 characters, and the whole `addon.xml` is part of every repository index download, so history must not accumulate there), and prepends the same entry to `CHANGELOG.md` (0.35.0, PR #83, is the model for the wording).
2. Merge it once `test (3.8)`, `test (3.11)`, `test (3.13)`, `compat-py38-requests`, `lint-type` and `build` are green.
3. Tag the merge commit: `git tag -a vX.Y.Z -m "X.Y.Z" <merge-sha> && git push origin vX.Y.Z`. The `build` workflow fails a tag that is not `v` + the `addon.xml` version. The repository add-on is released the same way on a `vX.Y.Z-repo` tag, checked against `repository.rivulet/addon.xml`; bump its version whenever its icon, `<dir>` URLs or digests change, since installed copies refetch them only on a version bump.
`build` also verifies that every `<assets>` path of `addon.xml` exists in the zip and that no shipped file has an executable bit (the add-on checker rejects one; `RunScript` does not need it). The add-on's `resources/screenshots/` must be exactly 1280x720 (`scripts/capture_screenshots.py` derives them from the 1400px `artwork/screenshots/` masters the README and site use) and the icons opaque.

## Runtime/Tooling Preferences

- **Python 3.8 is a hard floor** (Kodi 19 "Matrix"). No walrus-free worries, but no 3.9+ syntax or stdlib.
- Runtime dependency is declared to Kodi, not pip: `addon.xml` imports `xbmc.python 3.0.0` and `script.module.requests 2.22.0`. The `compat-py38-requests` CI job pins `requests==2.22.0` to hold that floor honest.
- `mypy` is capped `<2.0`: 2.x dropped `--python-version 3.8/3.9` and would silently discard this project's target. `pyproject.toml` `[tool.mypy]` sets `python_version = "3.9"` — the lowest current mypy accepts — with real 3.8 compatibility guarded by the CI matrix instead.
- Ruff: `select = ["E", "F", "I", "B", "UP"]`, `target-version = "py38"`, `line-length = 100`.
- Dependabot covers `github-actions` only; pip is excluded because these floors are decisions, not lag.

## Testing & QA

pytest, **coverage gated at `fail_under = 90`** with branch coverage on. The full suite runs in well under a minute — there is no excuse for not running it.

- **Kodi is faked, not installed.** `tests/kodistubs/install.py` is a context manager that snapshots `sys.modules`, injects fresh fake `xbmc`/`xbmcgui`/`xbmcplugin`/`xbmcaddon`/`xbmcvfs` modules, re-imports the targets against them, and restores everything exactly on exit, after joining any Home worker thread the session started (one that outlives its test re-imports `lib.ui.background` against restored `sys.modules` and fails an unrelated test). Fakes are per-test, and `tests/kodistubs/fakes.py:Env` records every Kodi call for assertions.
- **The fake `WindowXML` validates control ids against the real skin XML** (`tests/kodistubs/modules.py`), so a Python/skin mismatch fails in tests.
- **Tests are order-randomized** (`pytest-randomly`). Never rely on cross-test state. A nightly workflow (`.github/workflows/nightly-order.yml`, not a required check) sweeps fixed and random `--randomly-seed` values on 3.8 and latest Python; reproduce a failure with the seed it prints.
- **Property tests** (`tests/test_fuzz_*.py`, shared strategies in `tests/fuzz_strategies.py`) fuzz the Kodi-independent layer with Hypothesis: hostile JSON into `lib/library.py`, `lib/stremio/*`, `lib/homelayout.py`, and garbage bytes into every `lib/store.py` file. The default profile is derandomized, database-less and 75 examples (see `tests/conftest.py`), so CI is deterministic. To hunt, run `HYPOTHESIS_PROFILE=deep uvx --with-requirements requirements-dev.txt pytest tests/test_fuzz_*.py -n auto` (5000 fresh examples per property, a few minutes). Every crash it finds is a real bug: add the minimal input as an `@example` on the property, then fix `lib/`; do not narrow the strategy.
- **Warnings are errors**: `filterwarnings = ["error", ...]` (`pyproject.toml` `[tool.pytest.ini_options]`). `ResourceWarning` therefore fails the suite — this is why `lib/service_runner.py` closes `HTTPError` responses inside its health-check loop, and why `PERF203` there is deliberate.
- **Network is blocked at the socket level** by an autouse fixture in `tests/conftest.py`; use `FakeSession`/`FakeResponse` from there.
- **Process-wide module state is reset in one place**: `_fresh_process_state` in `tests/conftest.py` (watched set, pending library writes, `home._library_dirty`, the addon-catalog cache, previews). New module-level state that outlives a test goes there, never into per-file fixtures or hand clears.
- Windows are exercised by calling `onInit`/`onClick`/`onAction` directly, not through a Kodi event loop.
- `tests/test_glyph_coverage.py` and `tests/test_skin_xml.py` need real Estuary fonts at `/usr/share/kodi/addons/skin.estuary/fonts`; they run locally on a machine with Kodi installed and skip in CI. Expect everything to pass locally (skips only when optional deps such as PIL are missing).

CI gates every PR with six required checks: `build`, `lint-type`, `test (3.8)`, `test (3.11)`, `test (3.13)`, `compat-py38-requests`. `main` requires them plus conversation resolution and linear history; squash-merge only.
