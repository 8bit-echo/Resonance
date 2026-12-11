# Resonance

An ephemeral weekly discovery pool for [DroppedNeedle](https://github.com/DroppedNeedle/DroppedNeedle) v3.

DroppedNeedle already recommends music. What it has no notion of is a track that
is **on trial**: downloaded so you can actually hear it, kept only if you say so,
and quietly removed if you don't. Resonance adds that lifecycle.

Every week:

1. ListenBrainz publishes your **Weekly Exploration** and **Weekly Jams**
   (Monday). Within the hour, Resonance picks them up.
2. Anything already in the library is skipped; the rest is requested from
   DroppedNeedle one track at a time — tracks, never whole albums.
3. They appear in a **Resonance** playlist in Plex as they arrive.
4. Listen in Plexamp, and rate what you hear:
   - **4–5 stars** → kept, added to **Resonated**, and *loved* on ListenBrainz.
   - **3 stars** → kept and added to **Resonated**.
   - **1–2 stars** → moved to DroppedNeedle's recycle bin that day, and
     *hated* on ListenBrainz.
   - **no rating** → recycled 14 days after it appeared in Plex.

Nothing you didn't get from Resonance is ever a candidate for removal.

## Requirements

- **DroppedNeedle v3** (plugin `api_version = 2`; checked against v3.4.0).
- **The plugins directory mounted**, so the plugin survives a recreate:

  ```yaml
  volumes:
    - ./plugins:/app/plugins
  ```

- **A DroppedNeedle API key** (Settings → API keys, scope `full_access`). It
  acts as the admin who created it: requests are made in their name and removals
  need their curator rights.
- **Plex**, reachable from inside the DroppedNeedle container (not `localhost`),
  with the token of the account you rate with in Plexamp.
- **A ListenBrainz token** (listenbrainz.org → Settings). It names whose weekly
  playlists are used, and signs the love/hate feedback.

Single user: one ListenBrainz account, one Plex account.

## Install

```bash
cp -r resonance /path/to/droppedneedle/plugins/
```

Then in **Settings → Plugins**: fill in the four connection settings, set
`dry_run` to `true`, and enable it. Copying the folder runs nothing; enabling is
what runs it, as its own process with the server's privileges.

> **Uninstalling in DroppedNeedle deletes this folder** — code, `.git` and all.
> DroppedNeedle offers "uninstall" for a plugin whose manifest it cannot read,
> so keep the repository pushed somewhere else.

A v2 `state` file found in the folder is migrated on the first run.

## Settings

Every field is a text box; a nonsense value logs a warning and falls back to the
default. The three marked 🔒 are stored encrypted by DroppedNeedle.

| Setting | Default | Meaning |
|---|---|---|
| `droppedneedle_api_key` 🔒 | — | `dnk_…` key, scope `full_access`. |
| `droppedneedle_url` | `http://127.0.0.1:8688` | DroppedNeedle as the plugin sees it, inside the container. |
| `plex_url` | — | e.g. `http://192.168.1.10:32400`. |
| `plex_token` 🔒 | — | Your Plex account's token. |
| `plex_sections` | *(blank)* | Music section ids to search. Blank = every music section. |
| `listenbrainz_token` 🔒 | — | Your ListenBrainz user token. |
| `playlist_name` | `Resonance` | The pool, in Plex. |
| `graduated_playlist_name` | `Resonated` | Where kept tracks land. Blank disables. |
| `unrated_grace_days` | `14` | Time on trial, from when a track appears in Plex. |
| `graduate_rating_min` | `6` | Keep at this rating (Plex's 0–10, 2 per star). Lower ratings are recycled at once. |
| `love_rating_min` | `8` | Kept tracks rated this or higher are loved on ListenBrainz. |
| `hate_rating_max` | `4` | Recycled tracks rated this or lower are hated on ListenBrainz. |
| `max_tracks_per_run` | `30` | Cap on new requests from one week's playlists. |
| `watched_patches` | `weekly-exploration,weekly-jams` | ListenBrainz troi playlists to draw from. |
| `dry_run` | `false` | Log every decision, change nothing. |

**Start with `dry_run = true`.** One run tells you exactly what it would request,
keep and recycle.

Half stars fall between the bands: 3.5 stars is kept without a love, 2.5 stars
is recycled without a hate. ListenBrainz has no "like", so 3 stars sends nothing.
A cleared rating counts as no rating, never as a hate.

## Running it now

- `POST /api/v3/plugins/ext/resonance/run` (admin) — start a run.
- `GET /api/v3/plugins/ext/resonance/search` (admin) — what the panel shows:
  the last run, counts, tracks on trial with days left, recent log lines.
- Or toggle the plugin off and on; it runs on load.

## Watching a run

On the plugin page (admins, plugin enabled): the card's health line says what
the plugin is doing or how its last run went, and the **Resonance panel**
under it shows the counts, an **Activity** tab (the last 60 log lines, newest
first) and an **On trial** tab (each track with its days left, or
"downloading"). It refreshes every 10 seconds. The panel is `ui/panel.js`,
declared under `[plugin_ui]`; it runs sandboxed and can only reach the
`search` route.

From a shell:

```bash
tail -f plugins/resonance/tmp/resonance.log
```

Debug detail included, rotated at 2 MiB. Timestamps are UTC. The server log
(`docker logs droppedneedle`) gets the INFO lines too.

A track's journey through the log: `requested` → `imported … -> track <id>` →
`on trial (plex item …)` (the grace clock starts here) → `graduate` or `expire`.
A track stuck before `on trial` is one Plex has not got, or cannot be told apart
from another copy.

## How a track is found in Plex

DroppedNeedle v3's API does not expose file paths, and Plex's MusicBrainz id is
not the recording id ListenBrainz uses, so a track is matched on what both sides
agree on:

1. title, album, track and disc number (and duration, when known); or, failing
   that,
2. title, artist and duration — for an album Plex titles differently, such as a
   "Special Edition".

A match needs **exactly one** Plex track to fit. Two candidates is a warning in
the log and no match: a wrong item would read somebody else's rating.

## Things worth knowing

- **"Ephemeral" is a lifecycle, not a folder.** DroppedNeedle imports everything
  into its first library root. Resonance removes only a track it recorded
  itself, and only one added *after* it asked for it — a copy that was already
  there is never touched.
- **Removal goes to the recycle bin**, so it can be undone from DroppedNeedle.
- **A judged track never comes back**, even if ListenBrainz recommends it again.
  Judged tracks are remembered for 180 days.
- **The weekly cap is shared** across the watched playlists, in order. With the
  defaults, a full Weekly Exploration (50 tracks) uses all 30 and Weekly Jams
  contributes nothing that week.
- **Ratings are read hourly.** Ratings live in Plex, which DroppedNeedle cannot
  hear, so Resonance looks on every hourly tick. It also looks 45 seconds after
  any DroppedNeedle import, so the playlist fills in as tracks arrive.
- **A track that never downloads never blocks the rest.** It is given up on
  after twice the grace period.
- **ListenBrainz is called with its own User-Agent.** ListenBrainz answers 429
  to any User-Agent containing "DroppedNeedle" — the one the host's HTTP helper
  sends — so Resonance sets its own for those calls.

## Tests

```bash
python3 tests/test_pure.py
```

The manifest against the fields v3.4.0 accepts, settings parsing, the decision
and feedback matrices, Plex matching, state migration, and whole runs against
fakes of DroppedNeedle, Plex and ListenBrainz. No network, no host.

## Prior art

Resonance is the discovery half of [Dotify](https://github.com/mdickey/dotify),
rebuilt as a plugin.

## Licence

AGPL-3.0, matching DroppedNeedle.
