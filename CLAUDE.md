# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-file plugin (`plugin.py`) for [DroppedNeedle](https://github.com/DroppedNeedle/DroppedNeedle) **v3** (plugin `api_version = 2`, checked against v3.4.0). It adds an *ephemeral* weekly discovery lifecycle: ListenBrainz weekly picks are requested as single tracks, published to a Plex playlist, and then graduated or recycled by the rating given in Plexamp, with love/hate feedback sent back to ListenBrainz. `README.md` documents the user-facing behaviour and every setting; read it before changing lifecycle semantics. Single user by design.

The host is not in this repo. It runs as a container defined in `../../docker-compose.yml`, which mounts this directory at `/app/plugins/resonance`. v3 starts the plugin as **its own process** (`python3 -m droppedneedle_plugin plugin:Resonance`) and talks JSON-RPC over stdio; the helper module ships with the host at `../.sdk/python/droppedneedle_plugin.py`, which is the authoritative source for what `ctx` offers. Upstream docs: `PLUGINS.md` in the DroppedNeedle repo and droppedneedle.com/docs/writing-a-plugin — but the docs run ahead of the binary (see manifest below). The host's REST API is described live at `http://localhost:8688/openapi.json`.

**DroppedNeedle's "uninstall" deletes this whole directory, `.git` included**, and the UI offers it for a plugin whose manifest fails to parse. That happened once (2026-12-11) and cost the git history and the v2 state. Keep the repo pushed to a remote; never leave an unparseable manifest in place.

## Commands

```bash
python3 tests/test_pure.py     # the whole suite; no deps, no host, no network
```

`tests/test_pure.py` is a plain script that accumulates failures and exits non-zero. It loads `plugin.py` by path, which only works because **`plugin.py` imports nothing but the standard library** — not even `droppedneedle_plugin` (routes return plain `{"status", "body"}` dicts, which the helper accepts). Keep it that way. The `manifest` section checks `plugin.toml` against the keys the v3.4.0 parser accepts; the `run` section drives whole passes against a fake `World` (DroppedNeedle + Plex + ListenBrainz behind one fake `http`) and a fake `ctx` with `state_get`/`state_set`.

## Releasing

DroppedNeedle installs a plugin from its repository's **latest GitHub release** (the default branch only when there are none), and **Update** moves to the newest release. Releases are automated with release-please (`.github/workflows/release.yml`, `release-please-config.json`, `.release-please-manifest.json`):

- **Commit subjects must be Conventional Commits**, because they choose the bump and write `CHANGELOG.md`: `fix:` → patch, `feat:` → minor, `feat!:` or a `BREAKING CHANGE:` footer → major. `docs:`, `test:`, `ci:`, `chore:`, `refactor:` release nothing on their own. With squash merges, the PR title is the commit.
- Every push to `main` updates one open release PR. **Merging it** bumps `[plugin] version` in `plugin.toml`, tags `v<version>` and publishes the release. Don't edit `version` or the manifest by hand.
- Never move or delete a published tag (pinned installs stay on it), and never leave the repo with no release (Update stops for plain-URL installs).
- Put manual upgrade steps (like the v2 `state` file) in the release notes: updates run with no other instructions.
- `.github/workflows/ci.yml` runs the test suite on every push and PR. The release PR is opened with `GITHUB_TOKEN`, which does not trigger CI on it; it only changes the version and changelog, and CI runs again when it lands on `main`.

To exercise against the real host: set `dry_run = true` in Settings → Plugins, then toggle the plugin off and on (`run_on_load = true` makes that "run now"), or `POST /api/v3/plugins/ext/resonance/run`. To exercise from the host shell without the server, load `plugin.py` and the SDK's `HttpClient` by path and feed real settings through `secret run` (never print the tokens). The admin API key is refused `/api/v3/plugins`, so manifest errors only show in `docker logs droppedneedle`.

## Architecture

`plugin.py` is organised in banner-commented sections; each banner explains why the code below it is shaped that way.

**v3 gives a plugin no way into the server.** v2 Resonance called DroppedNeedle's Python services directly; none of that exists now (the server is Rust). Everything goes over HTTP via `ctx.http` with credentials from settings: `DroppedNeedle` (REST, `X-Api-Key` admin key — it acts as the admin who made it), `Plex`, and `ListenBrainz`. Each client raises `Unavailable` on any failure; callers degrade rather than crash.

**The DroppedNeedle calls** are only: `GET /me`, `GET /library/tracks?q=` (no recording filter exists, so search by title and keep rows with the right `recording_mbid`), `POST /requests/tracks` (409 = already owned), `DELETE /library/tracks/{id}?expected_revision=&delete_file=true` (recycle bin; `expected_revision` is required and is the row's current `row_revision`, so removal re-reads the row first; 404 = already gone, `STALE_REVISION` = retry next pass).

**Plex matching is the fragile joint.** v3's API exposes no file paths and Plex's `mbid://` guid is not the recording id, so `match_plex()` matches a DroppedNeedle row (`MATCH_FIELDS`, saved on the entry as `match` when the track is first found) against Plex search results: strict tier = title + album + track/disc number (+ duration if known); loose tier = title + artist + duration (required). **Exactly one candidate or nothing** — two means ambiguous and logs a warning, because a wrong item reads someone else's rating and can delete music nobody rejected.

**Provenance.** `_attach_track` only claims a library row whose `date_added` is after the request (`first_seen` minus 60 s). A copy that predates it is marked `graduated` with `note: already owned` and is never a removal candidate. A track that arrived but was never matched in Plex is given up on after twice the grace period the same way (`note: never matched in Plex`), because nobody could rate it; only one that never arrived (no `track_id`) is expired. `_expire` removes only the `track_id` recorded that way.

**The run (`_run`)** is: retry owed feedback → `_curate` (find, rate, judge) → `_acquire` (scheduled ticks only) → `_publish`. The weekly cadence is **not a timer**: `_acquire` consumes each ListenBrainz weekly playlist once (`state["consumed"][patch] = playlist_id`), so the first hourly tick after Monday's generation picks up the week. A playlist is consumed only when every pick was dealt with: an `Unavailable` from DroppedNeedle leaves it open for the next tick, while a `Rejected` (a 4xx on the request) skips just that pick. Entries record their `playlist`, and the cap counts entries from the current newest playlists that are not stale, so a retry or a late playlist never gets a second allowance. A failure in `_acquire` is caught so ratings and the playlist still update.

**Decisions** live in two tiny pure functions: `decide()` (graduate at `graduate_rating_min`; any lower positive rating expires at once; unrated/cleared expires after `unrated_grace_days` from `active_since`) and `feedback_score()` (love at `love_rating_min`, hate at `hate_rating_max`, nothing between, and **a rating of 0/None is never a hate** — Plex reports a cleared rating as 0). A rating lookup that fails leaves the track as it is: `decide()` is only called with a rating that was actually read. A 404 (`Missing`: deleted in Plex, or re-keyed by a rescan) clears `item_id` so the track is matched again, keeping `active_since`. Feedback that fails is kept as `feedback_due` and retried; it never blocks the verdict.

**Events.** Only `import_finished` is used, to run a *settle* pass (no acquisition) 45 s after an import burst. v3 gives `on_event` 5 s and **drops** events that arrive while one is being handled, so it only raises `_landed` and arms `_settle()`; `_settle` is the sole owner of lowering that flag. Plexamp plays never reach DroppedNeedle, so `playback_started` is not subscribed; ratings are read on the hourly tick.

**Playlist writes are expensive.** Plex's replace is delete-and-recreate, so `_publish` keeps a digest of the item set in `state["playlist_digest"]` and skips unchanged writes; a scheduled tick also confirms the playlist still exists (restores a hand-deleted one). The digest is recorded only after a successful write.

**State** is one JSON string under the host state key `state` (`ctx.state_get/set`, 1 MiB a value — it lives in DroppedNeedle's database, so it survives an uninstall of this folder): `{"tracks": {<recording_mbid>: entry}, "consumed", "playlist_digest", "last_run", "client_id", "listenbrainz_user"}`. Entry statuses `pending` → `active` → `graduated`/`expired`; terminal ones are tombstones for `TOMBSTONE_DAYS` (180) so a judged recording is never re-requested. When the host has no state, `_load_state` migrates a v2 file `./state` if present (`migrate_v2`). Losing state is survivable: unknown tracks stay in the library.

## Constraints that will bite you

- **The panel can only call four methods.** `ui/panel.js` is inlined into a sandboxed iframe (origin `null`, ~190px tall, white background) and talks to the page by `postMessage({id, method, params})`. The page answers only `sources.list`, `search.preview` (→ this plugin's `GET /search` route, JSON body), `get_settings` and `health.get`. That is why the status route is named `search`. `health_check()`'s message is shown on the card itself. The activity feed is in memory and re-seeded from the file log on load, since every settings save restarts the process. There is no node on this host; `deno` is at `~/.deno/bin/deno` for trying the script.

- **The manifest parser is stricter than the docs.** v3.4.0 accepts only: `[plugin]` name, display_name, version, api_version, entrypoint, command, capabilities, description, author, homepage; `[schedule]` interval_minutes, run_on_load; `[[settings]]` key, label, help, secret; `[[route]]` path, method, auth, rate_limit_per_minute (the documented `description`/`cards` are refused); `[plugin_ui]` entry, pages, external_url. Any unknown key makes the whole plugin invisible. The test suite's `manifest` section encodes this list.
- **ListenBrainz 429s any User-Agent containing "DroppedNeedle"**, which is what `ctx.http` sends by default. `ListenBrainz` sets `LISTENBRAINZ_USER_AGENT` on every call. The token budget itself is 30 calls / ~10 s, shared with anything else using the token; `_send` waits out one 429. The username is cached per token fingerprint in state, so `validate-token` is not called hourly.
- **Plex must be addressed by LAN IP**, not `localhost`: the plugin runs inside the DroppedNeedle container.
- **Do not try to stage trial tracks in their own folder.** DroppedNeedle imports into its first library root and `POST /requests/tracks` takes no destination. Isolation is by provenance, deliberately.
- **Removal is only ever by provenance.** Nothing Resonance did not request and see arrive may become a removal candidate.
- **Every setting arrives as a string.** Parse through `_as_int`/`_as_bool`/`_as_list`/`_as_url`, which warn and fall back to `DEFAULTS`. Add a new setting in three places: `DEFAULTS`, `Config.__init__`, and `[[settings]]` in `plugin.toml` (mark credentials `secret = true`; v3 encrypts those).
- **Failure mode is always "degrade, never crash".** Broad `except` with `# noqa: BLE001` and a reason is the idiom. Never record a state change for an action that did not happen.
- **`dry_run` must change nothing at all**: no requests, removals, feedback, playlist writes or state writes (the whole state is only saved when not dry-run).
- **Logging.** `attach_logging` gives the `plugin.resonance` logger its own stderr handler (INFO, lands in the server log) and a rotating DEBUG file at `logs/resonance.log` in the plugin's data folder (`ctx.data_dir`, i.e. `plugins/.data/resonance/`, which survives install, update and Remove; falling back to the plugin folder), with propagation off so debug lines don't flood the server log. Never `print` — stdout carries the protocol.
