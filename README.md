<p align="center">
  <img src="assets/icon.svg" width="128" height="128" alt="Resonance icon: rings rippling out from a dot">
</p>

<h1 align="center">Resonance</h1>

<p align="center">
  <strong>Weekly music discovery that cleans up after itself.</strong><br>
  A plugin for <a href="https://github.com/DroppedNeedle/DroppedNeedle">DroppedNeedle</a> v3, Plex and ListenBrainz.
</p>

---

## Why Resonance

Resonance started as a way to replace the discovery features of Spotify and
Apple Music on a self-hosted music setup. Those services put new music in front
of you every week, and if a song doesn't land you never think about it again.

Self-hosting can produce the recommendations: ListenBrainz builds weekly
playlists from your listening. The trouble is what happens next. To hear a track
in Plexamp you have to download it, and once it's downloaded it lives in your
library for good. Recommendations are good, but not every one deserves a
permanent home there. Download them all and your library fills up with songs you
heard once and didn't care for. Download none and discovery stops.

Resonance gives recommendations a trial period. Each week it downloads the new
tracks and puts them in a playlist of their own. When a track resonates with
you, a rating **graduates** it into your permanent library. Everything else is
cleared away, so your library only grows with music you chose to keep.

## At a glance

Resonance downloads your ListenBrainz recommendations every week so you can hear
them in Plexamp. **What you rate well stays; what you don't is recycled.**

```
ListenBrainz  ──►  DroppedNeedle  ──►  Plex "Resonance"  ──►  you rate it in Plexamp
weekly picks       downloads each      playlist, on trial          │
                   track                                           ▼
                                             kept  → "Resonated" playlist (+ love)
                                             recycled → DroppedNeedle recycle bin (+ hate)
```

| You give a track… | Resonance… |
|---|---|
| ★★★★ or ★★★★★ | keeps it, adds it to **Resonated**, and sends a *love* to ListenBrainz |
| ★★★ | keeps it and adds it to **Resonated** |
| ★ or ★★ | moves it to DroppedNeedle's recycle bin that day, and sends a *hate* to ListenBrainz |
| no rating | recycles it 14 days after it appeared in Plex |

**It only ever removes tracks it downloaded itself.** Music already in your
library is never touched, and anything recycled can be restored from
DroppedNeedle's recycle bin.

All these thresholds and names can be changed: see [Configuration](#configuration).

## Contents

- [Why Resonance](#why-resonance)
- [Quick start](#quick-start)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [How it works week to week](#how-it-works-week-to-week)
- [Telemetry](#telemetry)
- [Watching it work](#watching-it-work)
- [Troubleshooting](#troubleshooting)

## Quick start

1. In DroppedNeedle, go to `http://<your-droppedneedle-host>:8688/settings?tab=plugins`,
   paste `https://github.com/8bit-echo/resonance`, press **Preview**, then
   **I trust it, install**.
2. Open **Resonance** in the plugin list and fill in the
   [connection settings](#connections): DroppedNeedle API key, Plex URL and
   token, ListenBrainz token.
3. Set **Dry run** to `true` and enable the plugin. It runs straight away.
4. Read the [activity log](#watching-it-work). It lists every track it
   *would* request, keep and recycle.
5. When it looks right, set **Dry run** to `false`. From then on it runs by
   itself every hour; there is nothing to schedule.

Then just listen to the **Resonance** playlist in Plexamp and rate what you hear.

## Requirements

| You need | Why | Where to get it |
|---|---|---|
| **DroppedNeedle v3.4.0** | Resonance is a DroppedNeedle plugin (plugin API version 2), built and tested against v3.4.0. | [DroppedNeedle releases](https://github.com/DroppedNeedle/DroppedNeedle/releases) |
| **A DroppedNeedle API key**, scope `full_access` | To request tracks and send them to the recycle bin. It acts as the user who created it, whose role should be admin or trusted: any other role's requests wait for approval. | DroppedNeedle → Settings → API keys |
| **Plex Media Server** with your music library | Holds the playlists and your ratings. | |
| **Your Plex token** | Must belong to the account you rate with in Plexamp. | [Finding your Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/) |
| **A ListenBrainz account and token** | Supplies the weekly recommendations and receives love/hate feedback. | [listenbrainz.org/settings](https://listenbrainz.org/settings/) |

Resonance is built for **one person**: one ListenBrainz account and one Plex
account.

## Installation

No clone or download needed: DroppedNeedle installs plugins straight from GitHub.

1. Open DroppedNeedle's plugin settings at
   `http://<your-droppedneedle-host>:8688/settings?tab=plugins`.
2. Paste this repository's URL and press **Preview**:

   ```
   https://github.com/8bit-echo/resonance
   ```

   The preview shows the version, the exact commit and what the plugin asks to
   do. Press **I trust it, install**.
3. The plugin arrives disabled. Open **Resonance** in the plugin list and fill
   in its [settings](#configuration). Start with **Dry run** set to `true`.
4. Enable the plugin and save. It runs straight away, then every hour.

The plain repository URL installs the latest release. To pin a particular one,
paste its release URL instead, e.g.
`https://github.com/8bit-echo/resonance/releases/tag/v<version>`, from the
[releases page](https://github.com/8bit-echo/resonance/releases).

### Keep plugins across container rebuilds

DroppedNeedle keeps plugins in `/app/plugins` inside its container. Mount that
folder from the host, or recreating the container loses the plugin:

```yaml
# docker-compose.yml, DroppedNeedle service
volumes:
  - ./plugins:/app/plugins
```

### Updating

Press **Update** on the plugin in the plugin list. Nothing updates on its own.
A plugin installed from the plain repository URL moves to the newest release;
one installed from a release URL stays on that release until you install a
different one. Updating keeps your settings, what is on trial, and the log.

### Removing

**Remove** deletes the plugin's code. Your settings, what Resonance has on
trial, and its log are kept, so reinstalling picks up where it left off. Tracks
already downloaded stay in your library; nothing more is recycled while the
plugin is gone.

## Configuration

Settings live in DroppedNeedle under **Settings → Plugins → Resonance**. Every
field is a text box. A value that isn't a number where one is expected falls
back to the default, and one outside its range is pulled to the nearest
allowed value; both are logged as a warning. The ranges are 1-365 days for the
grace period, 1-100 for the weekly limit, 1-10 to keep, 1-11 to love (11
never sends a love) and 0-10 to hate (0 never sends a hate). Love is never
below the keep rating and hate is always below it, so a kept track is never
hated and a recycled one never loved. Fields marked 🔒 are stored encrypted.

Saved settings apply from the plugin's next run, without a restart. To run at once, turn the plugin off and on again: it starts a run a few seconds after loading.

### Connections

These four are required; the rest are optional.

| Setting | Default | What to enter |
|---|---|---|
| **DroppedNeedle API key** 🔒<br>`droppedneedle_api_key` | — | A `dnk_…` key with scope `full_access`. |
| **DroppedNeedle URL**<br>`droppedneedle_url` | `http://127.0.0.1:8688` | DroppedNeedle's address *as seen from inside its own container*. The default is right unless you changed DroppedNeedle's port. |
| **Plex URL**<br>`plex_url` | — | e.g. `http://192.168.1.10:32400`. Use your server's **LAN IP**: `localhost` won't work, because the plugin runs inside the DroppedNeedle container. |
| **Plex token** 🔒<br>`plex_token` | — | The token of the account you rate with in Plexamp. Playlists are created in that account and its ratings are read. |
| **Plex music sections**<br>`plex_sections` | *(blank)* | Comma-separated library section ids to search, e.g. `5,12`. Blank searches every music library. |
| **ListenBrainz token** 🔒<br>`listenbrainz_token` | — | From [listenbrainz.org/settings](https://listenbrainz.org/settings/). Decides whose weekly picks are used. |

### Playlists

| Setting | Default | What it does |
|---|---|---|
| **Discovery playlist**<br>`playlist_name` | `Resonance` | The Plex playlist of tracks currently on trial. Resonance rebuilds it as tracks arrive and leave; when nothing is on trial it is removed. |
| **Graduated playlist**<br>`graduated_playlist_name` | `Resonated` | Kept tracks are added here, and stay. Set to `off` to not keep a list (blank means the default). |

Both playlists are managed by Resonance. If you delete the discovery playlist by
hand, it is recreated on the next hourly run.

### Ratings and timing

Plex stores ratings from 0 to 10, **two points per star**. These settings use
that scale:

| Stars | 1 | 1½ | 2 | 2½ | 3 | 3½ | 4 | 4½ | 5 |
|---|---|---|---|---|---|---|---|---|---|
| **Plex value** | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |

| Setting | Default | What it does |
|---|---|---|
| **Keep at rating**<br>`graduate_rating_min` | `6` (★★★) | Tracks rated this or higher are kept. **Any lower rating recycles the track at the next hourly run.** |
| **Love at rating**<br>`love_rating_min` | `8` (★★★★) | Kept tracks rated this or higher send a *love* to ListenBrainz. |
| **Hate at rating**<br>`hate_rating_max` | `4` (★★) | Recycled tracks rated this or lower send a *hate* to ListenBrainz. |
| **Grace period (days)**<br>`unrated_grace_days` | `14` | How long an unrated track stays on trial, counted from when it appears in Plex. |

With the defaults, ratings in between the bands do the expected thing:

- ★★★½ is kept, with no love sent.
- ★★½ is recycled, with no hate sent.
- ★★★ is kept, with nothing sent: ListenBrainz has no "like".
- **Clearing a rating counts as no rating**, not as a hate. The track goes back to
  waiting out its grace period.

### Recommendations

| Setting | Default | What it does |
|---|---|---|
| **ListenBrainz playlists**<br>`watched_patches` | `weekly-exploration,weekly-jams` | Which of your ListenBrainz weekly playlists to draw from, in order. Use the playlist's `source_patch` name. |
| **Max tracks per week**<br>`max_tracks_per_run` | `30` | The most new tracks requested each week, **across all the playlists above combined**. |

The weekly limit is filled in order. With the defaults, a full Weekly
Exploration (50 tracks) uses all 30 places and nothing comes from Weekly Jams
that week. Raise the limit, or put `weekly-jams` first, to change that. The
limit is shared by the week's playlists even when they are published at
different times.

If DroppedNeedle can't be reached partway through a playlist, that playlist is
left open and the next hourly run requests the rest of it. A track that
DroppedNeedle turns down outright is skipped.

### Safety

| Setting | Default | What it does |
|---|---|---|
| **Dry run**<br>`dry_run` | `false` | `true` logs every decision and changes nothing: no downloads, no removals, no playlists, no ListenBrainz feedback. |

Because a dry run records nothing, each one reports the same decisions afresh.
Use it to check your settings, then turn it off.

### Usage ping

| Setting | Default | What it does |
|---|---|---|
| **Anonymous usage ping**<br>`telemetry` | `true` | Once a week, tells the author that one more install is running, and which version. `false` turns it off. See [Telemetry](#telemetry). |

## How it works week to week

**Monday.** ListenBrainz generates your weekly playlists. Within the hour,
Resonance notices the new week and requests each track from DroppedNeedle,
**one track at a time, never whole albums**. Tracks you already own are skipped.
Each week's playlists are used once, so there is nothing to schedule.

**As tracks download.** Each new track is added to the **Resonance** playlist
in Plex, about a minute after DroppedNeedle finishes importing it. Its grace
period starts when it appears in Plex, not when it was requested.

**Every hour.** Resonance reads your ratings from Plex and acts on them:

- **Kept** tracks leave the Resonance playlist, join **Resonated**, and stay in
  your library like any other music.
- **Recycled** tracks leave the playlist and go to DroppedNeedle's recycle bin.

Ratings are read on every run, which is hourly unless something starts one
sooner, because Plexamp tells Plex about a rating, not DroppedNeedle. A rating
can take up to an hour to have an effect.

### What Resonance will and won't do

- **It only removes what it downloaded.** A track counts as Resonance's only if
  Resonance requested it *and* saw it arrive afterwards. If you already had a
  copy, it is left alone forever.
- **Removal is reversible.** Recycled tracks go to DroppedNeedle's recycle bin.
- **A judged track never comes back.** Once a track is kept or recycled,
  Resonance won't request it again for at least 180 days, even if ListenBrainz
  recommends it again.
- **A track that never downloads doesn't hold anything up.** Resonance stops
  waiting for it after twice the grace period (28 days by default).
- **A track that downloads but is never found in Plex is left in your
  library.** Nobody could rate it, so it isn't treated as rejected. Resonance
  stops tracking it after the same 28 days.
- **A rating that can't be read is never treated as no rating.** While Plex is
  unreachable or the token is wrong, no track's grace period runs out.
- **Feedback is retried.** If ListenBrainz can't be reached, the love or hate
  is sent on a later run. The track is kept or recycled either way.

## Telemetry

Resonance has one way to find out whether anyone besides its author uses it: a
check-in, at most once a week, from each install. It is **on by default**, and
setting **Anonymous usage ping** to `false` turns it off.

Each check-in is a single request carrying exactly this:

```json
{"install": "3f9c0a…", "version": "3.1.0", "api_version": 2}
```

- `install` is a random id Resonance makes for this purpose alone. It isn't
  derived from your DroppedNeedle account, your tokens or anything else, and
  turning the ping off deletes it, so turning it back on starts a new one.
- Nothing else is sent: no names, tokens, URLs, tracks, ratings or listening
  history. Your IP address reaches the server, as with any request. It is used
  only to rate-limit check-ins, and is never stored.
- It is never sent during a dry run, and a ping that fails is silently tried
  again later. It can't hold up or break a run.

The receiving end is a small Cloudflare Worker whose source is in
[`workers/telemetry`](workers/telemetry). It keeps one row per install id:
version, and when it first and last checked in.

## Watching it work

### On the plugin page

Open **Settings → Plugins** in DroppedNeedle (as an admin, with the plugin
enabled). The plugin's card shows one line on what it is doing or how its last
run went. The **Resonance** panel underneath shows:

- counts of tracks on trial, downloading, kept and removed (kept includes
  tracks left alone because you already had them or Plex never found them);
- **Activity**: the latest 60 log lines, newest first;
- **On trial**: each track with its days left, or "downloading".

It refreshes every 10 seconds.

### Running it now

Any of these starts a run immediately, without waiting for the hour:

- Turn the plugin off and on again in **Settings → Plugins**.
- Save its settings.
- Call the API as an admin:

  ```bash
  curl -X POST -H "X-Api-Key: dnk_…" http://<droppedneedle>/api/v3/plugins/ext/resonance/run
  ```

The status the panel shows is also available as JSON:
`GET /api/v3/plugins/ext/resonance/search` (admin).

### The log file

Everything, including debug detail, goes to a file in the plugin's data
folder, on the host inside your mounted plugins directory:

```bash
tail -f plugins/.data/resonance/logs/resonance.log
```

Times are UTC; the file rotates at 2 MiB. The main points also appear in
DroppedNeedle's own log (`docker logs droppedneedle`).

A track's journey through the log looks like this:

```
requested  →  imported … -> track <id>  →  on trial (plex item …)  →  graduate  |  expire
                                           └─ grace period starts here
```

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| Nothing was requested this week. | The new week is picked up on the first hourly run after ListenBrainz publishes it, usually Monday. | Check that **ListenBrainz playlists** names playlists that exist on your ListenBrainz account, and that **Dry run** is off. |
| A track stays "downloading". | DroppedNeedle hasn't finished it, or couldn't find it. | Look for the track in DroppedNeedle's requests. Resonance gives up on it after twice the grace period. |
| A track downloaded but never appears in the playlist. | Plex hasn't scanned the new file yet. | Wait for the next Plex scan, or start one. If Plex still hasn't found it after twice the grace period, Resonance stops tracking it and leaves it in your library. |
| | The track is in a library that **Plex music sections** leaves out. | Add that section's id, or leave the setting blank to search every music library. |
| | Two Plex tracks match it equally well (the log names both). Resonance won't guess, because the wrong track would mean reading someone else's rating. | Remove the duplicate in Plex. |
| Plex warnings in the log, or nothing ever reaches the playlist. | Resonance can't reach Plex from inside the DroppedNeedle container. | Use the server's LAN IP in **Plex URL**, not `localhost`, and check the token. |
| ListenBrainz rate-limit errors (429). | The token allows about 30 calls every 10 seconds, shared with anything else using it. | Nothing: Resonance waits and retries once, and anything left over is retried on the next run. |
| A rating didn't do anything. | Ratings are read hourly, and are per Plex account. | Wait for the next hourly run. Check that **Plex token** belongs to the account you rate with in Plexamp. |
| The plugin disappeared from the plugin list. | DroppedNeedle couldn't read its `plugin.toml`, usually after a hand edit. | Its log (`docker logs droppedneedle`) gives the reason. Reinstall from GitHub; your settings and what is on trial are kept. |

A track that downloaded is matched in Plex on title, album, and track and disc
number; failing that, on title, artist and length (for albums Plex names
differently, such as a "Special Edition"). It needs exactly one Plex track to
match.
