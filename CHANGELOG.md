# Changelog

Full release history of the Rivulet add-on. `addon.xml` `<news>` carries only the current
release (Kodi's checker caps it at 1500 characters and the whole add-on.xml is part of every
repository index download). Newest first.

## v0.52.0

- New: works with the Trakt add-on. Movies and episodes played from Rivulet are identified by their IMDb or TMDB id, so episodes are no longer scrobbled as movies with the same name.
- Change: the player shows an episode's own title, with the show name and the season and episode number in their own fields.

## v0.51.1

- Fix: with a memory cache size set, skipping back after a video has played to the end no longer waits forever for data. Comes with rivulet-engine v0.38.1, installed automatically.

## v0.51.0

- New: skip intros, recaps and credits. A "Skip intro" button appears during the intro (timestamps from SkipDB and IntroDB); auto-skip is an option in Settings.
- New: the next-episode countdown starts when the credits begin, and an episode counts as watched once its credits start (when the timestamps match your release).
- New: Dolby Vision streams are labelled FEL, P7, MEL, P8 or P5. If your player decodes FEL, a setting puts FEL first (then P7), and another shows only FEL streams.

## v0.50.6

- Fix: ftp, archive and NZB streams whose name contains an emoji now reach the engine intact.
- Fix: plain http to some public domains (such as 3.de) is no longer treated as a local address, and logos hosted there load again.
- Fix: a malformed IMDb id or a minimum date in the library no longer causes errors.

## v0.50.5

- Fix: pressing Back on "Resume playback?" now cancels instead of starting from the beginning and losing your position.
- Fix: auto-play of the next episode respects your stream filters (cached only, no CAM, size limit).
- Fix: debrid links no longer start the torrent engine or join the swarm.
- Fix: search-as-you-type and the Showcase strip keep working after playback.
- Fix: local add-ons (IPTV, Stream4Me) are no longer uploaded to your Stremio account.
- Fix: add-ons with a query string in their address load their catalogs again.
- Fix: the engine supervisor recovers from more errors, and an interrupted engine download resumes.
- Fix: Stream4Me bridge accepts only local requests and caches results more safely.
- Fix: a malformed, deeply nested add-on response can no longer crash Kodi 19.

## v0.50.4

- Comes with rivulet-engine v0.37.0, installed automatically. It adds an optional disk-backed piece cache, an optional access token for the local API and Android library entry points. Kodi uses none of them, so nothing changes for you.

## v0.50.3

- Fix: Stream4Me finds more streams: CB01 movies and episodes, 1337x torrents, and slower channels such as ToonItalia now show up the first time you open a title.

## v0.50.2

- Fix: Stream4Me now shows streams for TV episodes, not only movies.

## v0.50.1

- Comes with rivulet-engine v0.36.1, installed automatically: the offline-download API stays off unless a key is configured (Kodi doesn't use it), and the engine's Docker image picks up security fixes.

## v0.50.0

- Fix: finishing an episode now moves Continue Watching on to the next episode on every Stremio client, and episodes watched in Rivulet get their tick in the official apps.
- Fix: skipping ahead no longer counts as time watched, so a title you skipped through is not marked watched.
- Fix: marking a title watched removes it from Continue Watching, and dismissing a title from Continue also removes it on your other devices.
- Fix: binge mode no longer queues episodes that have not aired yet.
- Fix: add-ons whose settings use "true"/"false" text are now read correctly, so their TV guide shows and they can be installed.
- Stremio profiles that may not manage add-ons can no longer change them from Rivulet; a notice explains why.
- Comes with rivulet-engine v0.36.0, installed automatically: offline-download support for Stremio apps and reverse-proxy path prefixes.

## v0.49.6

- Fix: a torrent that stalls part-way through no longer skips to the next episode. Rivulet says so, re-buffers and resumes from where it stopped, up to three times before giving up.
- Fix: resuming a torrent episode now buffers around the saved position instead of the start of the file.
- Fix: a torrent is kept for two minutes after playback stops and stays alive while paused, so replaying or resuming it doesn't start from scratch.
- Comes with rivulet-engine v0.35.0, installed automatically: updated BitTorrent library, and stalled reads are now logged.

## v0.49.5

- Fix: security updates for the streaming server. Comes with rivulet-engine v0.34.1, installed automatically.

## v0.49.4

- Fix: Home, search and the source list no longer come up empty on Kodi builds where Python's date parser fails (seen on CoreELEC).

## v0.49.3

- Fix: the source list now shows each Torrentio source's languages (e.g. `Torrentio · EN / IT`) on the second line of the row.

## v0.49.2

- Fix: films that are already out to stream or buy no longer keep the IN CINEMA tag for months; it now ends 45 days after release.

## v0.49.1

- Fix: the streaming server can no longer be crashed by a misbehaving peer or a malformed torrent, and torrent streaming is more efficient. Comes with rivulet-engine v0.34.0, installed automatically.

## v0.49.0

- New: a "Do not sort" option for the source list keeps the order the add-on gave, so an aggregator such as AIOStreams can put cached sources first.
- Fix: the streaming server can no longer be crashed by a malformed request. Comes with rivulet-engine v0.33.3, installed automatically.

## v0.48.1

- Fix: a message now says no details were found for a title when no add-on has them, instead of "No streams found".
- Fix: with a programme guide that is not in time order, a channel no longer loses what is on now. Comes with rivulet-engine v0.33.1, installed automatically.

## v0.48.0

- New: live channels show what is on now and next, with times, progress and the programme description, on the Live tab, in lists and in search. Add a programme guide address in Settings, Server add-ons, Live TV, IPTV guide URLs.
- New: selecting a channel plays it straight away; a channel with several sources opens the source list.
- New: a Recent channels row at the top of the Live tab, with what is on now; remove a channel from it with the context menu.
- Changed: channels show as square logo cards, and the logo no longer stretches across the background.
- Changed: live channels no longer appear in Continue and are never marked watched, as in Stremio.
- Changed: IPTV playlists are sorted by channel number and send the user agent and referrer the playlist asks for.
- Fix: changing the IPTV playlist addresses reloads the Live tab without restarting Kodi.
- Fix: searching as you type uses less memory and network on slow devices.
- Comes with rivulet-engine v0.33.0, installed automatically.

## v0.47.0

- Changed: cast, crew and genre links open the same coverflow as Home's lists, titled with the name, with Search's details and poster reflections.
- New: Search searches as you type, a moment after the last key; Enter is no longer needed.
- Changed: Settings reorganised into labelled groups with help on every option; options that do nothing in the current setup are greyed out, API keys and passwords are masked, and number fields have real limits.
- Fix: a ratings key paired with your phone is used right away and no longer wiped by the next Settings OK.
- Fix: playback progress is saved every few seconds and on pause or seek, so short sessions and external servers resume where you stopped.
- Fix: Brazilian Portuguese, Greek and Czech subtitles are found when you pick that language.
- Fix: Rivulet screens stay visible when reopened over a video playing in a window.
- Fix: a disabled Stream4Me or YouTube add-on is no longer treated as installed; trailers offer to enable YouTube.
- Fix: the Kodi buffer settings install now matches your Kodi version (Kodi 21+ keeps its cache in Settings > Services > Caching).
- Changed: smaller images on detail, source and showcase pages; long titles without a poster wrap.

## v0.46.0

- New: live TV from M3U playlists. Enter one or more playlist addresses in Settings, Server add-ons, IPTV playlist URLs (an Expert-level setting; for example the Free-TV list) and the channels appear on the Live tab, with their playlist groups as genres. Off by default; only for the built-in server. Comes with rivulet-engine v0.32.0, installed automatically.

## v0.45.0

- New: a Live tab on Home lists the sport, event and live-TV catalogs of your add-ons (types sport, sports, events, and TV catalogs named live or channels). TV-show catalogs stay under Series. Arrange Home lists can put any catalog on Live.

## v0.44.0

- Security: a video file that is really a playlist can no longer make the streaming server fetch addresses it should refuse, including its own control commands. Comes with rivulet-engine v0.31.0, installed automatically.
- Fix: Home no longer opens with a tab left empty when its rows finished loading at the same moment.
- Fix: on the series page, the underline under the selected season now spans the whole season name.

## v0.43.0

- Fix: with a memory cache size set, the streaming server downloads only what is coming up next (half the cache size ahead of playback) instead of the whole video, so it no longer fills the cache with parts it throws away and downloads again, which used to waste bandwidth and could stall playback. It also keeps the part you are watching right now and no longer logs a failed check each time it re-downloads a part. Closing a video while it waits for data no longer crashes the streaming server. Comes with rivulet-engine v0.30.2, installed automatically.

## v0.42.0

- Fix: with a memory cache size set, the streaming server no longer throws away the video just ahead of what you are watching when other people download from you, so it stops downloading those parts a second time. Comes with rivulet-engine v0.30.0, installed automatically.

## v0.41.0

- New: every screen now has the same look as Home and Search: the series page, the source list, the coverflow, the add-on screens and the dialogs.
- New: genres, cast, directors and writers on a title's page are buttons. A genre opens that genre's catalog; a person opens Search on their name.
- Fix: an add-on's trailer in the source list plays as a trailer, so it no longer asks to resume or records progress against the title.
- Fix: the cached-source count understands AIOStreams' small service tags, and is hidden when no source can be cached.
- Fix: Continue cards show their backdrop straight away, and Home posters no longer show a plate around artwork that is not 2:3.
- Fix: the settings icon on Home is a gear, not a sun.

## v0.40.0

- Fix: Continue watching now lists series you are following in another Stremio app. Finishing an episode there moves the series on to the next one, and Rivulet used to drop it from Continue at that point.
- New: as in the Stremio apps, a series you have caught up on comes back to Continue, on the new episode, once one airs. Rivulet checks your library series for new episodes every 6 hours. Remove it from Continue to hide it until the next episode.
- Fix: unusual data from your Stremio account, an add-on or a damaged settings file no longer makes Rivulet fail. Among others, "Mark as watched" now sticks on a title whose account record held a negative watch count.

## v0.39.0

- New: Settings > Server resources > "Piece cache folder" moves downloaded torrent data off the add-on's data folder, for example to a USB drive, a hard disk or tmpfs, so streaming does not wear out an SD card or eMMC.
- Fix: with the memory cache on, high-bitrate (4K) streams no longer stutter and stall. The cache now drops what you have already watched before what is about to play.
- Change: the streaming server is updated to rivulet-engine 0.29.0.

## v0.38.1

- Fix: you can type straight into Search from a keyboard. The search bar has the focus when Search opens, and letter keys no longer trigger Kodi shortcuts such as the shutdown menu. Enter opens Kodi's keyboard; confirm it to search.

## v0.38.0

- New: series get the watched check on their poster too, as in the Stremio apps: it appears once you have watched an episode, here or in another Stremio app.
- Fix: marking a series as watched or unwatched, or adding or removing it from the library, on its page no longer has its check undone by Home a moment later.
- Change: Home and the coverflow show watched checks from a saved copy of your Stremio library instead of asking your account each time, so they load faster. The copy is deleted when you sign out.
- New: Kodi's add-on browser shows screenshots of the current Home, series page and search.

## v0.37.0

- New: movies you have watched, here or in another Stremio app, get a check mark on their poster in Home and the coverflow, and the poster menu can mark a movie as watched or unwatched.
- New: movies still showing in cinemas, with no digital release yet, carry an IN CINEMA tag, as in the Stremio mobile app.
- Change: a movie or episode now counts as watched at 70%, the same point the Stremio apps use, so stopping during the credits still marks it watched.

## v0.36.0

- New: episodes you watched in other Stremio apps get a watched tick on the series page as soon as it opens, and "Mark as watched" on a series ticks every episode in a way the Stremio apps understand too.
- Fix: changing your add-ons in Rivulet while logged in no longer deletes add-ons you installed from another Stremio app or the website. Rivulet now fetches your account's add-on list before saving it.
- Fix: a source add-on that times out or fails is retried twice before its results are given up on, so slow add-ons are less often missing from the source list and search.

## v0.35.0

- New: a new Home replaces the old one. Tabs for Home, My Stuff, Movies, Series and Anime, a large hero with backdrop, logo, plot, scores and "Ends at", and one poster row at a time. Arrange Home (Settings > Home screen) adds, hides, reorders and copies lists between tabs; your old row choices carry over once.
- New: a new series page with season tabs, episode rows with progress and watched ticks, and a new one-page search with an on-screen keyboard and a Discover row.
- New: IMDb, Rotten Tomatoes (critics and audience) and Metacritic scores with optional OMDb and MDBList keys, which can be typed on your phone by scanning a QR code. Search, add-on links and Stremio sign-in can use the phone too.
- Change: dialogs are now always dark and rounded (the "Dark dialogs" setting is gone), with a softer background dim, translucent panels, pill-shaped buttons and a 350 ms fade on the busy spinner.
- Fix: Kodi no longer crashes when you leave Home and Rivulet exits. Home now releases its list items before its window closes.
Thanks to TheGildedGoo (RevRivulet) for the original work these are based on.

## v0.34.0

- New: what you watch in other Stremio apps now shows up in Rivulet. Progress and watched titles from your Stremio account are pulled in after login and every 15 minutes, without overwriting anything newer on this device ("Sync playback progress to your Stremio account" setting).
- Fix: while a video plays, opening Rivulet from Kodi's menus brings Rivulet back over the video instead of returning to it. Before, you had to stop playback first.

## v0.33.0

- New: remove a title from Continue watching. Open the context menu on a played card in My Stuff and confirm.
- New: optional "Keep torrents after playback (seed)" setting under BitTorrent, off by default. When on, the streaming server keeps seeding after you stop watching.
- New: optional dark, rounded dialogs (Settings, "Dark dialogs"), off by default.
- Fix: titles from provider lists (Netflix/Disney+-style catalogs) open and find streams again, including shows typed as "tv", and stream addons that only take IMDb ids are no longer left out.
- Fix: an addon that answers with an empty meta no longer hides the title from Cinemeta, and a quick meta failure is retried.
- Fix: search no longer waits for the slowest catalog once results are in; it tells you how many catalogs were too slow.

## v0.32.0

- Changed: the bundled Rivulet Engine streaming server is updated to v0.27.0, whose settings variables now start with RIVULET_ instead of STREMIO_. Rivulet sets them for you, so nothing changes in the addon settings; the server is downloaded again once after updating.

## v0.31.0

- Changed: the streaming server is now called Rivulet Engine and is updated to v0.26.0. Rivulet downloads it from its new home, rivulet-kodi/rivulet-engine; the downloaded program is now named rivulet-engine, so it is fetched again once after updating.

## v0.30.1

- Fix: Rivulet opens again on Kodi 22. It failed with "Something went wrong" because Kodi 22's new Python bindings refused how Rivulet set up its windows.

## v0.30.0

- Updated: the bundled streaming server is now stremio-server-go v0.23.0, with faster torrent, archive and Usenet streaming and lower memory use.
- Improved: archive (rar/zip/7z/tar) and Usenet streams reuse the download already in progress when Kodi reopens or resumes them, instead of starting over.

## v0.29.0

- Updated: the bundled streaming server is now stremio-server-go v0.21.0, which closes several ways other devices or web pages could use it without permission.
- Fix: "Preparing stream" no longer retries for up to ten minutes on a dead torrent or a crashed server. It gives up after two minutes without progress, waits longer between retries, and tells you when the server has stopped.
- Fix: ftp and magnet links now wait for the streaming server, and magnet links are pre-buffered like other torrents.
- Fix: the torrent is released on the server when playback ends, instead of staying active until it times out.
- Fix: Rivulet checks that the program on the server and Stream4Me ports really is the server or bridge before using it.
- Fix: passwords inside stream links no longer appear in the Kodi log.
- Fix: downloading the streaming server retries and resumes after a dropped connection.
- Improved: when a catalog has more pages than Rivulet loads, you now see a notice instead of a silently shortened list.
- Fix: resume points use the current Kodi API, removing deprecation warnings on Kodi 20 and later.

## v0.28.0

- Fix: stopping a movie flashed the earlier screens one after another and ended on the main menu. When playback stops, Kodi reloads the Rivulet folder it was started from, which opened a second copy of Rivulet on top of the source list. Rivulet now notices it is already running and stays put, so stopping returns to the source list, and Back goes one screen per press.
- Fix: Rivulet now waits until Kodi has fully closed the player before showing its screens again, and ignores clicks and Back presses made while the video was playing.
- Fix: Back works on every loading spinner within a fraction of a second, including catalog, title, cast, library, My Stuff, addon catalog and addon install loads. Cancelling keeps you on the current screen and the late result is discarded.
- Fix: Back presses were sometimes lost while a screen or spinner was closing. Rivulet's windows no longer play a closing animation, which made Kodi drop them.
- Fix: a Back pressed just before a spinner appeared closed the screen underneath. It now cancels the spinner.
- Fix: Back during "Preparing stream" now cancels within a second, also while the download statistics are being fetched.
- Improved: syncing your addons to your Stremio account after an install shows a cancellable "Syncing addons…" spinner.
- Fix: Kodi no longer logs "Kodi is not playing any media file" after a stop; your last position is still saved.

## v0.27.1

- Fix: after "Preparing stream" finished, the source list could sit on screen for up to half a minute before playback began, while subtitles were still being fetched. A source picked in that time was played as soon as the first one started, so "Preparing stream" reopened again and again and the first stream failed to open. Subtitles are now fetched while the stream is being prepared, the dialog stays up until playback starts (showing "Loading subtitles…" for at most 8 seconds if they are late), and extra picks made meanwhile are ignored.

## v0.27.0

- Fix: searches and catalogs could show a single result called "[X] AIOStreams", or nothing at all. That entry was an error message from a busy AIOStreams server, not a title. Rivulet now treats it as a failed request and shows the results from your other addons.
- Improved: search asks all your addons at the same time instead of one after another, so one slow addon no longer holds up the rest. Back now cancels a search right away.
- Improved: when a search finds nothing, Rivulet tells you why: none of your addons can search (enable Cinemeta), every addon failed, or which addons did not answer. "No streams found" no longer appears for an empty search.
- Fix: while preparing a torrent stream, Rivulet now passes the source's own trackers to the streaming server, so torrents find peers sooner. It also picks the largest video file in a torrent, not the largest file of any kind, and files smaller than the buffer size no longer stall before playback.
- Fix: the position where you stopped watching was not saved when playback ended. It is now.
- Fix: the built-in streaming server accepted connections from other devices on your network without a password. It now listens only on this device, unless DLNA or a public proxy URL is turned on.
- Changed: the built-in streaming server is updated to stremio-server-go v0.20.1. It reports real download speed and peer counts, keeps more downloaded torrents in its cache, no longer re-reads the end of a video on every seek, and brings a long list of stability and security fixes.
- Improved: the bridge addon writes one log line per failing source instead of two.

## v0.26.0

- New: the built-in streaming server now runs on Intel/AMD Android devices (x86_64 and 32-bit x86), such as Android-x86 boxes, Chromebooks and emulators. On x86_64 these used a generic Linux build that could not look up any address, so torrents never connected; 32-bit x86 was not supported at all.
- Changed: the built-in streaming server is updated to stremio-server-go v0.19.0.

## v0.25.0

- Fix: the bridge addon could list another film's file under a title (asking for "Il padrino" returned "Le ali della libertà"). Each result now belongs to the title asked for.
- Fix: most bridge streams (StreamingCommunity above all) were refused by their servers. They are now requested the same way the source addon requests them.
- Fix: Kodi could hang when quitting while the bridge was running. It now quits in a few seconds.
- Fix: after updating Rivulet, the bridge kept running the old version until Kodi was restarted. It now switches to the new one within seconds.
- New: mega links from the bridge play again. They are resolved when you press play instead of when the list is built.
- Improved: HLS and DASH streams play through inputstream.adaptive when it is installed, which starts them much faster. Rivulet also waits longer for a slow stream to start before reopening the source list.
- Improved: after the first episode of a series, the bridge finds the next ones in about a second. Opening a series also starts the lookup for its first episode in the background, and bridge sources that keep failing are skipped for a while.
- Improved: bridge subtitles are passed on to the player.
- New: the addon catalog also lists the community catalog from stremio-addons.net (over 600 addons). Adult addons appear only when "Hide adult content" is off.

## v0.24.2

- Fix: Torrentio showed no streams on any platform. Its server was rejecting Rivulet's requests; they now go through.

## v0.24.1

- Changed: the optional local bridge addon is now offered only to Italian users (Italian interface or preferred audio language) who have its source addon installed. For them it is on by default and can be switched off; everyone else no longer sees its settings.
- Fix: the bridge addon failed to start on Kodi 20 and later.
- Improved: bridge lookups search only the channels that can serve the requested type. A slow lookup that runs out of time keeps going in the background, so opening the same title again shows the full list at once. This mostly helps TV episodes.
- Improved: the bridge no longer writes a line to the Kodi log on every health check.

## v0.24.0

- New: the embedded streaming server now works on Android, including Android TV and Google TV boxes. Android does not let Kodi run a downloaded program, so Rivulet now loads the server into Kodi itself when that happens. It switches automatically, with nothing to set up. Settings -> Streaming server -> Force library mode (Android) skips the first attempt. A server update installed this way takes effect the next time Kodi starts.
- Fix: on 32-bit Android boxes (armeabi-v7a Kodi, such as the Xiaomi Mi Box), torrents containing a file of 4 GB or more never started playing. They now stream normally.
- Improved: the bundled streaming server moves to 0.16.1 on every platform, installed in place on first run. It adds settings for tuning HLS transcoding and fixes transcoding when the server is bound to a LAN address.

## v0.23.0

- Fix: torrent sources with few peers often never started playing. Rivulet finished "Preparing stream" and handed over to Kodi, and Kodi gave up twenty seconds later without receiving a single byte. The bundled streaming server now fetches the part of the file the player is actually waiting for first, instead of a quarter of a gigabyte from the start and the end of the file all at once, and Rivulet keeps the stream warm while Kodi opens it so the server does not set it aside in between.
- Fix: when a buffering attempt timed out, the next one started again from the very beginning of the file and threw away everything already received. It now carries on from where the previous attempt stopped.
- Fix: Rivulet no longer starts playback early straight after an attempt that received nothing, unless the server shows it is still making progress.
- New: when a source clearly cannot download as fast as it plays, for example a 4K remux shared by a handful of peers, Rivulet says so before playback starts, so the buffering that follows is not a surprise.
- Improved: the bundled streaming server moves to 0.14.0 on every platform, installed in place on first run. It also closes several security holes found in a review and honours the BitTorrent soft speed limit setting.

## v0.22.2

- Fixed: hardened addon response parsing, stream-token decompression, subtitle URLs and server error redaction against malformed or hostile third-party data.
- Fixed: preserved addon flags during updates and kept local disabled state out of account synchronization.
- Improved: bounded addon fan-out latency, removed background-thread shutdown hangs, fixed late stream results, and expanded regression coverage.

## v0.21.1

- Fix: on a series' page, both the season bar and the episode list looked focused at once. The selected season pill stayed brightly filled while you were browsing episodes, and the current episode row kept its full highlight while you were picking a season, so nothing on the screen told you which of the two the remote was actually driving. Each list now shows its strong highlight only while it has focus, and marks its selection dimly otherwise.

## v0.21.0

- New: on Android and Android TV, Rivulet now sets up its streaming server by itself. It used to refuse outright, saying the server was not supported, and the only way to watch anything from a torrent source was to run a server on another machine and point Rivulet at it. The refusal was too pessimistic: the problem was never Android as such, it was where the file was being put - Kodi's own data folder sits on a storage area Android will not run a program from under any circumstances. Rivulet now installs into its private application storage instead, which most boxes do allow, and simply tries to start it. Where the device's own security policy still forbids it - typically an untouched Android 10 or newer - it says so and goes on watching for a server elsewhere on your network, exactly as before, so nothing that used to work has changed.
- New: the Android server is now a native build. The one Rivulet would have used could not look up any address, because Android does not provide the system file that kind of program reads its name servers from, so every tracker and peer lookup failed even though the server itself was running. The native builds ask Android itself, and no longer depend on a system library that no device ships. If you set up a server by hand to work around any of this, Rivulet will not touch it: an explicit server path or address still wins.
- Improved: the bundled streaming server moves to 0.12.1 on every platform, installed in place on first run, keeping the working one if the update cannot be completed.

## v0.20.1

- Fix: in the sources list, the DL/CACHED column coloured every row the same, and the whole column changed colour as you moved the selection - land on a row that needs downloading and the already-cached rows turned orange with it, so the one column that tells you which sources will start instantly was telling you about whichever row you happened to be on. Each row is now coloured by its own state. The resolution badge on unfocused rows had the same fault and is fixed with it.
- Fix: in a series' episode list, the thumbnail, episode number, title and description did not line up. The number sat visibly below the title beside it, because the two are drawn in different type sizes and Kodi centres each within its own space, and the whole block of text sat 13 pixels below the centre of the picture next to it. All four now line up, and the selected row shows its episode number in bold alongside the title, instead of emphasising only half of the row.

## v0.20.0

- New: add-ons can be browsed and installed from inside Rivulet, instead of typing a manifest URL with a remote control. Add-ons -> "Add addons" now offers the add-on catalogs your installed add-ons already publish: Cinemeta ships one, listing the official add-ons plus about ninety-five community ones, each with its logo and description. Picking one installs it. An add-on that needs configuring on a web page cannot be set up from a television, so those are marked and offer to take a configured manifest URL instead of installing something that would not work. Roughly one entry in six is a dead link by now; those fail when you try them, the same way any add-on that goes offline does.
- New: the sources list can filter, not just sort. Settings -> Playback gained a minimum resolution, a maximum file size, a switch to drop cam and telesync rips, and a cached-only switch for debrid users. All are off by default. A source whose title Rivulet cannot parse is always kept, because hiding a source because our own parser failed would be a bug rather than a filter; the one exception is cached-only, where an unknown cache state is what you asked to exclude. If your filters would empty the list, Rivulet shows every source and says so, so a filter you forgot about can never look like "no sources found".
- New: your Stremio library is writable from Rivulet. A title's context menu can add it to your library or take it off, and mark an episode watched or unwatched, and those changes reach your other devices. Before this, the library row could only show what the phone or the desktop app had put there. Removal is recorded the way Stremio records it, so a title removed here stays removed instead of reappearing on the next sync, and a failed write says so rather than pretending it worked.
- New: Series now opens with a "New episodes" entry when shows you are part-way through have aired something you have not seen. It counts only episodes that have actually aired, sits above the catalogs, and disappears entirely when there is nothing new, so it is never a dead row.
- New: add-ons can be reordered. Add-on order decides which add-on is asked first for catalogs and for sources, and until now the only way to change it was to remove and reinstall in sequence. The action menu gained Move up and Move down, the list keeps your place after a move, and the new order syncs to your Stremio account.
- New: adult content is hidden by default. Community catalogs carry it, and a television in a living room is the worst place to meet it by accident. Whole catalogs that are adult are skipped before they are even fetched, and individual titles are filtered out of catalogs, search results and the links inside a title's own page. Settings -> Home -> Hide adult content turns it off. The add-on protocol has no official marker for this, so the check reads the fields add-ons do provide and matches whole words only, which keeps titles like "Analyze That" out of it.
- New: search-only catalogs now sort to the top of every catalog list. A catalog that requires a search term has nothing to show until you type one, so leaving it in install order among browsable catalogs meant clicking it and getting a prompt instead of a page.
- Fix: the streaming server no longer stays on an old version forever. The server binary was only ever downloaded when none was installed, so a Rivulet update that pointed at a newer server never actually delivered it - the only way off the old one was deleting the file by hand. Rivulet now records which version it installed and upgrades in place when that changes, once per session, and keeps the working binary if the upgrade cannot be completed or cannot be run.
- Fix: on iOS and tvOS, Rivulet no longer downloads a streaming server it can never start. Those systems refuse to run a program the app downloaded itself, so the download was wasted before it began. Rivulet now says so immediately and keeps watching for a server elsewhere on your network, which is the way to use it on an Apple TV. Everything that does not need that server - browsing, search, and sources that play a direct link - works as before.
- Fix: when sources fail, the log now says which add-on and why. It used to record only how many failed, and the reason was written at a level Kodi does not keep by default, so a log sent with a bug report could not show whether an add-on was refusing a subscription key, timing out or answering nonsense. The visible line now names each failing add-on with its reason, while still never writing your add-on URLs or their error text, which can contain your keys.
- Fix: opening the add-on catalogs is much cheaper. Cinemeta describes its catalogs eleven different ways, and Rivulet fetched every one of them in turn - eleven requests returning three hundred rows for about a hundred distinct add-ons - then loaded every logo before the list would draw. It now makes two requests, fetches them together, remembers the answer for a few minutes, and fills the list in as it goes, which is the difference between waiting and browsing on a Raspberry Pi. The list can also be searched, since a hundred entries is too many to scroll with a remote.

## v0.19.2

- Fix: one misbehaving add-on could silently take its own sources out of the picker, and leave the list waiting on them forever. Each add-on is asked for streams on its own background worker, but only network errors were caught there - anything else (an add-on answering with a malformed stream list, or a single entry odd enough to break the quality/size parsing) killed that worker before it could report back, so its sources vanished and the picker kept waiting on an answer that was never coming. Every failure is now contained to the one add-on that caused it, and the log finally names which add-on failed instead of only counting them.

## v0.19.1

- Fix: on Windows, an empty command-prompt window opened on top of Kodi, and closing it only brought it straight back. The streaming server Rivulet runs in the background is a console program, and Windows hands one its own window unless it is told not to; closing that window stopped the server, which Rivulet then restarted, opening a new one. The window is now suppressed outright, along with the brief flash that appeared right after the server was downloaded for the first time. Linux, macOS and Android never showed it and are unaffected.

## v0.19.0

- New: an add-on can now be switched off instead of removed. Until now the add-on manager offered only install and remove, so silencing a source that returned nothing useful - or an official add-on that cannot be removed at all - meant losing its settings and reinstalling it from its manifest URL later. Picking an add-on now opens a short menu with Disable (or Enable) and Remove. A disabled add-on stays installed and keeps its place, but is no longer asked for catalogs, titles, streams or subtitles, and its catalogs stop lighting up Home's rows. The state is local to this Kodi box and is not pushed to your Stremio account.

## v0.18.0

- New: "Continue watching" and "Library" are now one "Continue" screen. They were largely the same list - a title you are part-way through is usually also one you saved - so two Home rows meant guessing which one held what you wanted. The new screen shows everything at once in four labelled rows: what you are part-way through, what to play next, what you have finished, and what you saved but never started. A title that was in both lists now appears once. The played rows are read from Rivulet's own records, so they work when you are logged out or offline, where "Library" could only offer "Login to Stremio".
- Fix: a series vanished from "Continue watching" the moment you finished an episode - exactly when you wanted the next one. Watching an episode to the end took the whole show off the row, so on one setup two shows being actively watched were hidden while three barely-started films stayed. Finished shows now move to a "Next up" row that names the episode to play next, such as "S1E3", and only move to "Recently watched" once there is genuinely nothing left.
- Fix: three faults on the new screen that only showed on a television. A row could come up blank and leave the screen unresponsive until you pressed Back; a title's progress bar ran wider than its poster; and the highlight around the focused poster fell 32 pixels short of the artwork on every row.

## v0.17.0

- Improved: searching now returns one row per title, with the closest matches first. Every add-on that can search was asked the same question and the answers were simply stacked, so a title came back once per add-on that had it - on one setup "alien" filled the browser with 96 posters covering 57 actual titles, and 41% of what you scrolled through was something already passed. Duplicates are now collapsed into a single row that keeps the fullest information of the copies, since each add-on trims its search results differently. Order follows what you typed: an exact title first, then titles starting with it, then titles containing it as a word. Within those, the better-known title leads - "alien" now opens on the 1979 original, where before "My Stepmother Is an Alien" could sit above "Aliens". Titles that merely share a name still each get their own row.
- Improved: in the poster browser, the focused title's year, rating and runtime are now one flowing line instead of three fixed-width boxes. Kodi cannot size a box to its text, so the one width had to fit everything and fitted nothing: a series' year range was cut short ("2010-2017" showed as "2010..." on Sherlock) while a runtime pressed against both edges. The rating also now says "IMDb 9.0" rather than a bare coloured number, which was as easy to read as a percentage or a season count.
- Fix: a series still running showed a dangling dash after its start year - "2022–" - on the poster browser, the title screen and the source list. It now reads "2022–now", translated in every supported language.

## v0.16.1

- Fix: 0.16.0's new logo reached everything except the place you look at most - the mark drawn in the header of Rivulet's own screens still showed the old artwork. Home, Discover, Search, the detail and stream screens and the add-on manager now all carry the new ripple mark.

## v0.16.0

- Changed: Rivulet has a new logo - concentric ripple rings around a play button, the "drop hits water" reading of the name. It replaces the old mark everywhere: the addon icon, the repository icon, both fanart backdrops and the project site. Flat by design, one teal-to-indigo accent, no glow - the old mark had both and neither survived small sizes.
- Improved: a round of measured performance work, aimed squarely at Raspberry Pi and TV boxes. Playback starts sooner when several subtitle add-ons are installed - they are now asked together instead of one after another, so one slow add-on no longer delays every play by its full timeout. The stream list no longer redraws itself completely every time a late add-on answers; new sources are appended under your cursor instead. Opening the addon from a favourite, a widget or a Settings button loads noticeably less code, as does the background service at every Kodi boot.
- Improved: less strain on SD cards and eMMC. The metadata cache no longer rewrites its whole file once per fetched title - a cold "Continue watching" open now writes once instead of up to fifteen times - and reopening the row when everything is already cached writes nothing at all. The playback-progress bookkeeping that runs every 15 seconds during playback does a fraction of the work it did. And the streaming server's log file, which only ever rotated at startup, is now kept bounded for the whole session, however many days Kodi stays up.
- Fix: on Android TV boxes, where the embedded streaming server can never run, the background service kept re-checking for it every 5 seconds for the entire session - over 17,000 pointless wake-ups a day. It now checks once every 5 minutes, and still notices an external server appearing at your Server URL within that window.

## v0.15.0

- New: a "Continue watching" row at the top of Home. Rivulet has recorded where you stopped in every title since 0.5.0 - it is what drives the resume prompt - but there was no way to see what you were in the middle of, so getting back into a half-watched series meant remembering what it was and going looking for it. The new row lists the titles you are partway through, most recent first, one entry per series however many episodes you have started. It appears only when there is actually something to resume, and can be switched off in Settings - Home screen. Picking a title works exactly like picking it anywhere else, resume prompt included. To make room for a ninth row, Home's menu rows are slightly more compact.
- Improved: the grey plate behind Home's account status line is gone. It was the one place a hairline colour was used as a 720x48 fill, and it read as a grey slab - most obviously when logged out, where the short "Not logged in" left most of it empty. The coloured status dot and the dark backdrop already carry the information, so nothing is lost.

## v0.14.0

- New: Rivulet can open itself when Kodi starts. On a box that exists to run Rivulet, every boot ended with the same walk into Videos to launch the addon; the new "Open Rivulet automatically on Kodi startup" switch in Settings - Home screen does that walk for you. Off by default, and it waits for the skin to finish coming up before launching, so it cannot open into a half-drawn screen.
- Fix: scrolling through a catalog that was still loading in the background threw the selection back to the first poster every time a page arrived, and the further you had scrolled the more violent the jump. The cursor now stays on the poster you were looking at while the rest of the list fills in behind it.

## v0.13.0

- Fix: opening a catalog showed only the first page the add-on chose to serve and gave you no way to reach the rest. Some lists serve 20 titles at a time, so a 400-title list opened as 20. Catalogs are now walked in full: the poster browser opens straight away on the first page and the rest fill in behind you as they arrive, rather than making you wait for the whole list. A catalog that does not page still costs a single request, exactly as before.

## v0.12.0

- Fix: catalogs that are not film, series or anime had become unreachable. 0.10.0 replaced the single "Discover" row with one row per type, and anything an add-on published outside those three - a whole add-on's worth of catalogs, or the "anime.movie" and "anime.series" that some publish - had nowhere left to appear. On one setup that hid 20 of 51 installed catalogs, including every catalog of one add-on. Home now has an "Other" row for whatever Movies, Series and Anime do not cover. It appears only if you have such an add-on installed, and can be switched off in Settings like the other three. The three rows also recognise a type's base now, so "anime.movie" and "anime.series" list under Anime.

## v0.11.0

- Fix: the poster browser printed every title twice - once as the large heading, and again in small type over the artwork of the focused poster, where it landed on top of whatever that poster already had in its lower-left corner. The copy over the artwork is gone; the heading stays.
- Fix: opening Settings dropped you straight into the Server URL box in edit mode, where the arrow keys typed into the box instead of moving between settings, so Back was the only way out. Server URL now sits in "Streaming server" underneath the "Run embedded server" switch, and Settings opens on that switch instead. Your existing address is kept.

## v0.10.0

- New: Home opens straight into Movies, Series or Anime. Each row lists only the catalogs of that type, headed by the add-on publishing them, so the type is no longer repeated on every line and two add-ons offering "Popular" are finally told apart.
- New: Rivulet's own progress, countdown, busy, confirmation and picker dialogs. Kodi drew these in whatever skin you use, so mid-flow the add-on dropped out of its own look entirely; they now match the rest of the screens.
- New: the "next episode in N seconds" countdown can be skipped with OK to play immediately. Previously OK did nothing and the only key that worked was BACK, which cancelled it.
- Improved: buffering no longer redraws the whole "Preparing stream" panel for every chunk received; only the numbers that actually changed are written.

## v0.9.1

- Fix: the background artwork was far darker than intended on Home, the poster browser and the stream list. 0.9.0 redrew the screens but left the previous interface's dimming underneath the new one, so the two stacked: on Home the fanart came out roughly twice as dark as it was meant to, and on the right of the screen it was almost invisible. Every screen's backdrop now uses the brightness the design actually calls for.
- Fix: the poster browser had a faint horizontal band running across it, about three quarters of the way down, where two parts of the background shading met. It is gone, and the shading behind the posters is now one continuous fade.
- Fix: four labels stayed in English whatever language Kodi was set to - the heading above the source list, and the Add-ons, Discover and Search screen names in each of those screens' headers. All four now follow Kodi's language setting. No new translations were needed; the words were already translated and simply were not being used.
- Improved: in the stream list, a source's resolution badge is now outlined rather than filled unless that row is selected, so the highlighted source stands out instead of every row competing for attention. A source with no cache information now shows a dash instead of leaving a gap in the column.
- Improved: the account line on the Home screen has a small status dot - accent-coloured when you are logged in, dim when you are not.
- Improved: a series' episode list is slightly wider, giving long episode titles more room before they are cut off.

## v0.9.0

- Changed: every Rivulet screen has been redrawn for a television. The windows are now authored at 1920x1080 instead of 1280x720, so text is roughly half again as large and readable from a sofa rather than a desk. Selection now looks the same everywhere - the highlighted row is filled and marked with a bright blue bar down its left edge - where before each screen did its own thing. Nothing moved: the same screens are in the same places and every key does what it did.
- New: the stream list no longer crams everything into one long line. A source's resolution is now a colour-coded badge, and its size, seeder count and whether it is cached each have their own column, so you can compare sources down the screen instead of reading each row end to end. The release type and the codec/HDR tags are separated too, and the panel on the left counts how many sources, how many add-ons and how many cached results the search actually returned.
- New: a series' screen now tells you what you are looking at - how many seasons it has, how many episodes are in the season you are on, and its year and rating. Episode numbers are separated from episode titles rather than run together.
- New: episodes you started but did not finish now show how far you got, as a bar under the thumbnail and a percentage beside it. Rivulet already recorded this locally for the resume prompt; it was simply never shown.
- New: the poster browser now names where you are - the add-on and catalog you opened, or the search you ran - instead of an anonymous header.
- Fix: the "%d%% WATCHED", source-count and season/episode-count labels, and the on-screen key hints, are translated in all fourteen languages Rivulet ships rather than being English-only.
- Note: Kodi does not let an add-on ship its own fonts - a window can only use fonts the skin you are running defines. Rivulet's screens ask for the sizes Estuary provides, which is Kodi's default skin. On a third-party skin that does not define them, Kodi substitutes its own default font and the type scale will look flatter than intended; everything remains legible and usable.

## v0.8.0

- Changed: Rivulet now has one interface instead of two. It had quietly carried both its own screens and an older set of plain Kodi folder listings, and keeping both was not free for you: the browse-by-year and cast-and-crew features in 0.7.0 went into the old listings only, which is why they seemed missing until 0.7.1 added them a second time. The old listings are gone, so everything now lives in one place and a new feature can only arrive in the screens you actually use. Nothing you navigate to day to day changes.
- Improved: searching for an actor, director or writer now puts their real credits first on every screen. That ranking previously existed only in the old listings, so the search you actually used did not have it.
- Improved: a title's actors are now handed to Kodi while it plays, so the cast shows up in Kodi's own playback info alongside the title and artwork.
- Note: if you saved a Kodi favourite pointing at one of Rivulet's old folder listings, or used one in a skin widget, it will no longer open that listing - it now lands on a short screen offering Settings. Open Rivulet normally instead. Playing a saved stream link still works.

## v0.7.1

- Fix: catalog rows named "Search" did nothing whatsoever when picked. Some add-ons - The Movie Database add-on among them - publish catalogs that can only be searched, never browsed, and Rivulet listed them anyway and then silently gave up. Picking one now asks what you are looking for and searches that catalog, and those rows are marked "search only" so they read differently before you pick them. A catalog that comes back empty, or an add-on that fails, now says so instead of appearing to ignore you.
- Fix: browsing by year was effectively unreachable, and so was a title's cast and crew. Both arrived in 0.7.0 but only on Rivulet's plain directory listings, not on the screens you actually navigate. Cinemeta's "New" catalog now opens straight into its list of years - 2026 back to 1920 - because that catalog cannot be browsed without one; and every other catalog that offers genres exposes them on the context menu (the "C" key, or your remote's menu button), leaving normal browsing exactly as it was. Cast and crew is on the same context-menu button while you are looking at a title, on the poster coverflow and on a series' episode screen. Pick an actor, director or writer to see what else they worked on.
- Fix: two Cinemeta catalogs, "Last videos" and "Calendar videos", were listed but could never show anything - they need information only Stremio's own home screen supplies. They are no longer offered.

## v0.7.0

- New: browse a catalog by year, or by genre. Stremio add-ons can declare which filters each of their catalogs supports, and Cinemeta declares over a hundred years as well as every genre - so the "New" catalog now opens with a Filter row listing 2026 back to 1920, and "Popular" and "Featured" list genres. Pick one and the catalog reloads filtered; the row then reads "Filter: 1972" so you can see what is applied, and offers Clear filter to drop it again. Catalogs that declare no filters are unchanged.
- New: find a title's cast and crew, and everything else they worked on. Every film and series row now has a "Cast & crew" entry in its context menu, listing the actors, directors and writers the add-on reported. Pick a name and Rivulet searches for that person across every add-on you have installed; pick a genre and it opens that catalog. Results that genuinely credit the person are listed first, ahead of titles that merely mention the name - nothing is hidden, because a Stremio search matches titles and credits alike and there is no way to ask an add-on for one without the other.
- New: Rivulet now hands a title's actors to Kodi itself, so the cast appears in Kodi's own info dialog and anywhere else your skin shows it.
- Fix: several parts of the interface were shown in English whatever language Kodi was set to. Twelve of the thirteen translations were missing all five of the Home screen's row descriptions, and the two progress messages you see on every search and every stream lookup had never been translatable at all, along with the season bar, the "Not logged in" status and two add-on management messages. All of them are now translated in every language Rivulet ships. The check that was supposed to catch this only verified that translations contained nothing unknown to English, never that they covered it, so it is now pinned both ways - including that no translation loses a "%s", which would have failed mid-dialog.
- Fix: installing Rivulet's recommended advancedsettings.xml is now atomic. Interrupted halfway - a power cut, routine on a TV box or Raspberry Pi running off an SD card - it could leave a half-written file, which Kodi then discards entirely; and because Rivulet never overwrites an existing advancedsettings.xml, that broken file could never be repaired by installing it again.

## v0.6.1

- Fix: stopping a stalled stream still took the best part of a minute before Kodi responded. 0.5.6 blamed the wrong network timeout; the one that actually governs it is the low-speed window Kodi applies to playback reads, which a stalled stream sits in at zero bytes per second until it expires. It is now Kodi's own default instead of triple it, taking a stop from around 57 seconds to around 20. Not instant - an add-on cannot interrupt Kodi's own reader - but a third of the wait. NOTE: if you already installed Rivulet's advancedsettings.xml it is never overwritten, so edit curllowspeedtime to 20 yourself, or delete the file and re-install it from Settings.

## v0.6.0

- New: add-ons are now queried all at once instead of one after another, and the stream list opens as soon as the first one answers rather than waiting for the slowest. If you run several stream add-ons this removes whichever is slowest or unreachable from the wait; if you run only one, there is nothing to overlap and you will not notice a difference. Remaining results drop in live while you are already browsing, with a line telling you more are still on the way, and the row you have highlighted stays highlighted as the list re-orders around it.
- Fix: an add-on still waiting on its timeout could keep Rivulet running in the background after you had already left the stream list, which could hold up Kodi. Those lookups are now abandoned the moment you walk away.

## v0.5.8

- Fix: with "play next episode automatically" enabled, stopping an episode yourself started the next one anyway. Stopping is you saying you are done, so it now returns to the stream list and stays there; the next episode only auto-plays when an episode actually finishes. The same applied to stopping an episode that had been auto-played - that no longer keeps the chain going either.
- New: Rivulet now tells you when it has been updated. Kodi installs add-on updates silently, so the first time you open Rivulet after a new version lands you get a brief notification saying which version you are now on. It appears once per update, never on a fresh install.

## v0.5.7

- Fix: Rivulet would start playing a torrent as soon as the first half-megabyte arrived, even when the swarm was far too slow to keep up - so playback began and then stalled seconds later. It now checks the measured download speed first: if the source cannot fill the rest of your configured buffer almost immediately, it keeps buffering (showing live speed and peer count, cancellable) instead of starting into a stall. Fast sources still start just as quickly as before, and a slow-but-working source still plays rather than buffering forever.

## v0.5.6

- Fix: pressing stop on a stalled torrent could leave Kodi frozen for up to three minutes. Rivulet's recommended advancedsettings.xml doubled Kodi's network timeout, and Kodi waits for the reader to give up before it can finish stopping. That timeout is back to Kodi's own value, with one retry instead of two, so stopping a stuck stream is now bounded at about a minute in the worst case. Patience with slow-but-moving torrents is unaffected - that is a separate setting, left as it was. NOTE: if you already installed Rivulet's advancedsettings.xml, it is never overwritten - edit it yourself, or delete it and re-install it from Settings, to pick this up.
- Fix: the log claimed "pre-buffer complete" when playback had in fact started early on a partly-filled buffer, which was misleading in exactly the logs where it mattered - a stream stalling seconds after it started. It now says which of the two happened.

## v0.5.5

- Fix: Rivulet's icon, fanart and screenshot gallery were missing in Kodi's own Add-ons browser when installing from the Rivulet repository. The repository was publishing those images to different paths than the ones the add-on declares, so Kodi asked for them and got nothing back. The screenshots added in 0.4.20 should finally be visible.
- Improved: the metadata cache now keeps itself under a fixed size budget rather than a fixed number of titles. A TV series entry is far bigger than a film's (it lists every episode), so the old limit could let the cache grow to a few megabytes and rewrite all of it each time a title was cached - the opposite of what it was there for on SD-card and eMMC installs.

## v0.5.4

- Fix: seeder counts were missing from nearly every Torrentio result, and the few that did appear were usually wrong. Torrentio states the count before the file size, which Rivulet was not reading, so it fell back to guessing at other numbers in the release name. It now reads Torrentio's own marker: the count is correct on every row, and sorting by seeders works properly. Checked against 100 live Torrentio results.

## v0.5.3

- Improved: a long stream list now uses about half the memory it did, and writes about half as much to storage. Each row carries a hidden copy of its stream details, which is now compressed - roughly 200KB less on a title that returns several hundred sources. Best felt on TV boxes and SD-card installs, where storage writes are the scarce resource.
- Improved: Kodi 19 loads one less module on every navigation.

## v0.5.2

- Improved: every screen opens faster. Rivulet used to load its whole network stack on each navigation, even on screens that never go online - the Home screen now loads a fifth of the code it did before, and the stream list, player and catalog views open around four times sooner. Most noticeable on TV boxes, Raspberry Pi and other low-power devices.
- Improved: long stream lists appear sooner - the text tidy-up that runs over every row is about eight times quicker, which adds up over the hundreds of sources a popular title returns.
- Improved: stepping through a show's seasons no longer re-downloads that title's details once per season; they are reused for a few minutes.
- Improved: the poster coverflow scrolls more smoothly - the background image is no longer re-sent to the skin on keypresses that do not change the highlighted title.
- Improved: Rivulet re-reads its add-on list and saved state from disk far less often, writes its playback progress more compactly, and the background service no longer touches the disk every couple of seconds while nothing is playing - less wear on SD cards and internal storage.

## v0.5.1

- New: the stream list's second line now describes the file itself - audio format and channel layout, languages, bitrate, release group and tracker - instead of repeating the add-on name.
- New: debrid sources say whether they are ready to play: the service code shows green when the file is cached and orange with "DL" when it still has to be downloaded first. Torrentio, Comet, StremThru and every built-in AIOStreams format are recognised.
- New: Dolby Vision profile markers (P5/P7/P8, FEL, MEL, BL+RPU, Hybrid) and editions like IMAX, Extended or REPACK now show on the row, so a native DV remux can be told apart from a re-mapped conversion without starting playback first.
- Improved: the add-on name moved to the end of the first line, and is dropped entirely when every source came from the same add-on.

## v0.5.0

- New: the next episode now plays automatically when one finishes, with a cancellable countdown, preferring a release from the same group as the episode you just watched. Turn it off, or change the countdown, under Playback.
- New: what you watch is now written back to your Stremio account - progress, resume position and watched state - and Rivulet offers to resume where you left off. Progress is kept locally too, so resume works logged out.
- New: RAR/ZIP/7z/TAR/TGZ, NZB and FTP streams now play through the streaming server instead of silently failing.
- Fix: magnet links whose info hash is in Base32 form no longer produce an unplayable link, and percent-encoded trackers are decoded before use.
- Fix: the player's info panel no longer reads "Not available" - it now shows the title's own description, falling back to the release/size/seeders of the file playing.
- Improved: streams that can only be opened in the Stremio app now say so instead of failing as "no playable stream".
- Improved: seeder counts in the stream list are marked with a triangle instead of the old "S50" prefix, and subtitle add-ons' own labels are carried through.

## v0.4.22

- Fix: while a stream was playing, play/pause and the on-screen playback controls did nothing until you backed out of the addon and returned to the video - every Rivulet screen is a Kodi modal dialog, and Kodi sends all input to the topmost dialog rather than to the player. All open screens now step aside when playback starts and come back exactly where you left them when it ends.
- Fix: the player's info panel showed "Not available" with a placeholder image instead of the title and poster of what you picked.
- Improved: torrent streams now report their real file name to Kodi, so the correct media type is used instead of leaving Kodi to guess.

## v0.4.21

- Fix: 32-bit Android and Android TV devices (e.g. Chromecast with Google TV) were detected as an unknown CPU architecture (armv8l) and the server-binary download failed with "No release asset for this platform".
- Fix: on Android the addon now says up front that the embedded streaming server cannot run there and to point Server URL at a server running elsewhere, instead of failing with a confusing download error.
- Improved: a downloaded server binary is now verified to be executable, and the "no release asset" message now names the detected platform.

## v0.4.20

- New: README and the project site now show a real screenshot gallery of the current UI, generated by a new scripts/capture_screenshots.py (drives a running Kodi over its JSON-RPC socket).
- New: Kodi's own Add-ons browser now shows real screenshots for Rivulet instead of empty placeholders.

## v0.4.19

- Fix: quitting Kodi while the streaming-server binary was still auto-downloading no longer hangs shutdown until the download finishes.
- Fix: a crashed embedded server now releases its log file immediately on restart.
- Improved: stream resolution and Stremio account requests now reuse HTTP connections - snappier browsing and playback start on slow devices.

## v0.4.18

- Fix: Home screen's second line per row (e.g. "Browse catalogs from your installed addons" under Discover) was a hardcoded English literal that never translated, even when the row's own main label correctly did (e.g. "Scopri" in Italian). Now localized like every other string.

## v0.4.17

- New: Rivulet's UI is now translated - Italian, German, French, Spanish, Portuguese (Brazil), Dutch, Russian, Polish, Turkish, Chinese (Simplified), Japanese, Korean and Arabic, on top of English. The language follows Kodi's own interface-language setting automatically (Settings > Interface > Language), with no addon setting to configure.

## v0.4.16

- New: the embedded stremio-server's full configuration is now exposed under Settings (5 new sections: BitTorrent, Server resources, Server proxy, Server add-ons, Server diagnostics) - peer/tracker/encryption tuning, memory caps, idle-torrent timeout, proxy relay, Bitmagnet/Torznab indexers, DLNA casting and more, instead of only being controllable via environment variables. Changing any of them restarts the embedded server automatically, same as the existing Server URL setting already does.

## v0.4.15

- Fix: pressing Back from search results fell straight through to the Home menu instead of returning to the previous screen (Search had no screen of its own to return to).
- New: Search now remembers past queries (clearable) and lets you re-run one instead of retyping - Kodi's on-screen keyboard has no live-typing autocomplete, so this history list is the closest equivalent.

## v0.4.14

- Fix: Settings > Account had no way to log in - clicking "Sync addons now" while logged out just said "Login to Stremio" with nowhere to do it. Added dedicated Login/Logout buttons there.
- Fix: the Kodi repository add-on used a schema Kodi 21+ no longer supports ("no directory matching" error) and could not be installed/updated on Kodi 21.

## v0.4.13

- New: a Kodi add-on repository (repository.rivulet) is now published, so Rivulet can update itself automatically instead of needing a manual zip reinstall for every release.
- New: a project site with install instructions and docs is published to GitHub Pages.

## v0.4.12

- New: Library and Add-ons now have their own custom screens (no more dropping to the classical Kodi directory).
- New: Add-ons screen lets you install from a manifest URL and remove addons directly.
- New: the streams screen shows year, runtime, rating and genres, and drops repeated provider names when every source is from the same addon.
- New: Discover's poster wall fades softly at both edges instead of a hard cut.
- Fix: backing out of a nested screen (Discover, a title's sources, ...) now correctly returns to the previous screen instead of sometimes jumping back to the Home menu.

## v0.4.11

- Fix: playback now takes the screen immediately - video no longer starts hidden behind the menu until you press Back.
- Fix: stopping playback no longer briefly spawns a duplicate Home screen.

## v0.4.10

- Fix: an addon that's briefly unavailable no longer freezes the UI - streams/search now query addons in parallel instead of one at a time.
- Fix: an expired Stremio session now prompts a clean re-login instead of silently failing.
- Fix: installed addons' info now refreshes automatically instead of going stale forever.
- Fix: a rare crash could leave a screen stuck open; screens now always close properly.
- Fix: two addon actions running at the same time could silently lose one of them - now safely retried.
- Security: the streaming server binary download now always verifies its integrity before installing.

## v0.4.9

- Fix: logging in no longer wipes addons you installed while logged out - addon sync is now a proper two-way sync.
- New: Settings > Account > "Sync addons now" to force and confirm a sync.
- New: a loading spinner (with progress and cancel) now shows during Search/Discover/Streams lookups instead of a frozen screen.
- Fix: the app icon's logo graphic is now properly centered.

## v0.4.8

- Fix: movies no longer show a pointless "Play" step - pick a movie and go straight to sources.
- Fix: a stray "[/B]" no longer shows on the top stream row.
- Fix: Library and Add-ons no longer fail to open from the new Home.
- Home menu got icons, short descriptions and a login-status line.

## v0.4.7

- New: a custom, non-standard Home/Discover/Search/Detail/Streams UI (Library/Add-ons/Settings still classic).
- Showcase now reports errors (notification + log) instead of failing silently.
