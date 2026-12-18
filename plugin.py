"""Resonance: an ephemeral weekly discovery pool for DroppedNeedle v3.

DroppedNeedle already generates weekly recommendations. What it has no notion of
is a track that is *on trial*: downloaded so you can hear it, kept only if you
say so, and otherwise removed. Resonance adds that lifecycle.

Each week (ListenBrainz regenerates its weekly playlists on Monday):

  ListenBrainz weekly-exploration / weekly-jams
    -> recordings you do not already own
    -> DroppedNeedle acquires them, one track at a time
    -> the "Resonance" playlist in Plex
    -> you rate what you hear, in Plexamp
    -> 3+ stars: graduate. It stays, and joins "Resonated".
                 4-5 stars also sends ListenBrainz a love.
       1-2 stars: removed today, and ListenBrainz gets a hate.
       unrated:   removed once the grace period (14 days) lapses.

Four surfaces are in play, because no single one is enough:

  * the plugin protocol gives the hourly beat, the settings, a little state,
    and the import_finished event;
  * DroppedNeedle's own REST API, under an admin API key, requests tracks,
    finds them in the library and moves them to the recycle bin;
  * Plex's HTTP API holds the ratings and the playlists - DroppedNeedle cannot
    write a Plex playlist, and ratings given in Plexamp never reach it;
  * ListenBrainz's API supplies the weekly picks and takes the feedback.

DroppedNeedle runs a plugin as its own process and offers no way into the
server's code. Everything Resonance needs from the host - who it acts for,
the Plex and ListenBrainz credentials, the library catalogue - arrives as
settings (the secret ones encrypted by the host) or over the REST API.

"Ephemeral" is a lifecycle, not a directory. DroppedNeedle places every import
into its first library root, so isolation is by provenance instead: Resonance
only ever removes a track it recorded itself, acquired for this pool. Nothing it
did not put there is a candidate for removal, ever.
"""

import asyncio
import collections
import hashlib
import json
import logging
import logging.handlers
import re
import sys
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# ---------------------------------------------------------------------------
# Defaults. Every setting is a text field, so every value arrives as a string
# and garbage is the normal case, not the edge case.
# ---------------------------------------------------------------------------

DEFAULTS = {
    "droppedneedle_url": "http://127.0.0.1:8688",
    "droppedneedle_api_key": "",
    "plex_url": "",
    "plex_token": "",
    "plex_sections": "",
    "listenbrainz_token": "",
    # Plex's 0-10 scale: one star is 2.
    "graduate_rating_min": "6",
    "love_rating_min": "8",
    "hate_rating_max": "4",
    "unrated_grace_days": "14",
    "max_tracks_per_run": "30",
    "playlist_name": "Resonance",
    "graduated_playlist_name": "Resonated",
    "watched_patches": "weekly-exploration,weekly-jams",
    "dry_run": "false",
    "telemetry": "true",
}

# The plugin API this was built for; plugin.toml's api_version.
PLUGIN_API_VERSION = 2

# Kept in step with plugin.toml by release-please (the marker below); never by hand.
VERSION = "3.0.1"  # x-release-please-version

LISTENBRAINZ_API = "https://api.listenbrainz.org/1"
# Sent to ListenBrainz and the telemetry endpoint instead of the host's default.
USER_AGENT = f"Resonance/{VERSION} (+https://github.com/8bit-echo/resonance)"
# How long any one call to DroppedNeedle, Plex or ListenBrainz may take.
HTTP_TIMEOUT = 30.0
# The longest a rate-limited ListenBrainz call waits before its one retry.
RATE_LIMIT_WAIT_MAX = 15.0

# Where troi records which patch generated a playlist, inside the JSPF extension.
JSPF_EXTENSION = "https://musicbrainz.org/doc/jspf#playlist"
RECORDING_PREFIX = "https://musicbrainz.org/recording/"

# ListenBrainz generates these weekly, so past 8 days at least one cycle has been
# missed. Age is deliberately the only staleness test.
STALE_AFTER_DAYS = 8

# The key the whole pool lives under in the host's plugin state (1 MiB a value).
STATE_KEY = "state"
# Where an unreadable state value is kept before it is replaced.
STATE_BACKUP_KEY = "state_unreadable"

TRUTHY = {"1", "true", "yes", "on", "y"}
FALSY = {"0", "false", "no", "off", "n"}
# What turns the graduated playlist off. A blank value means the default, the
# same as for every other setting, so turning it off takes a word.
DISABLED = {"off", "none"}

# How long to wait after an import before looking again.
#
# Imports land in bursts - a week's picks finish seconds apart - and each pass
# ends in a playlist rewrite that Plex implements as delete-and-recreate.
# Coalescing the burst into one pass is the difference between the playlist
# filling in and the playlist flickering thirty times. Plex also needs a moment
# to scan a new file before it can be found there at all.
IMPORT_SETTLE_SECONDS = 45

# The anonymous weekly check-in (the `telemetry` setting, on by default). It
# answers one question - how many installs are running, on which versions - and
# sends nothing else: a random id made for this purpose, the plugin version and
# the plugin API version. Never the DroppedNeedle user, a token, a URL or a
# track. The receiving end is workers/telemetry in this repository. Blank turns
# the check-in off for everyone.
TELEMETRY_URL = "https://resonance-telemetry.8bit-echo.dev/v1/ping"
TELEMETRY_INTERVAL = timedelta(days=7)
# A check-in is never worth holding up a pass for.
TELEMETRY_TIMEOUT = 10.0
TELEMETRY_STATE_KEY = "telemetry"

# How long after loading the plugin starts its own first run: long enough for
# the host to finish initialising it and deliver settings.
STARTUP_DELAY_SECONDS = 5

log = logging.getLogger("plugin.resonance")


# ---------------------------------------------------------------------------
# The log file.
#
# Every interesting decision this plugin makes is a deletion, so a run that goes
# wrong invisibly is the one failure it cannot afford. The host keeps the
# plugin's stderr in the server log; Resonance also tees every record, debug
# included, into a file in the plugin's data folder, which the plugins volume
# makes readable from the host:
#
#     tail -f plugins/.data/resonance/logs/resonance.log
#
# The data folder, not the code folder: an install, update or Remove replaces
# the code folder, and the log has to outlive those. If the data folder is not
# writable it falls back to the code folder. Nothing here is allowed to be
# fatal: no file means no file log, not no plugin.
# ---------------------------------------------------------------------------

LOG_DIR = "logs"
LOG_FILE = "resonance.log"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUPS = 3

# Marks our handlers so a rebuilt instance replaces them instead of stacking.
LOG_HANDLER_TAG = "_resonance_log"


def attach_logging(logger: logging.Logger, folders: list[Path]) -> Path | None:
    """Give `logger` its own stderr handler (INFO) and file handler (DEBUG).

    Propagation is switched off because the host's root handler would otherwise
    copy every debug line into the server log. Returns the file's path, or None
    when no folder could take it.
    """
    for existing in list(logger.handlers):
        if getattr(existing, LOG_HANDLER_TAG, False):
            logger.removeHandler(existing)
            existing.close()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    stderr = logging.StreamHandler(sys.stderr)
    stderr.setLevel(logging.INFO)
    stderr.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    setattr(stderr, LOG_HANDLER_TAG, True)
    logger.addHandler(stderr)

    formatter = logging.Formatter("%(asctime)s.%(msecs)03dZ %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    # UTC, matching the timestamps in the state.
    formatter.converter = time.gmtime
    for folder in folders:
        path = folder / LOG_DIR / LOG_FILE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(
                path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
            )
        except OSError as exc:
            logger.debug("no file log at %s (%s)", path, exc)
            continue
        handler.setFormatter(formatter)
        handler.setLevel(logging.DEBUG)
        setattr(handler, LOG_HANDLER_TAG, True)
        logger.addHandler(handler)
        return path
    return None


# How many recent lines the panel on the plugin page can show.
ACTIVITY_LINES = 60


class ActivityFeed(logging.Handler):
    """Keeps the last INFO-and-above lines in memory for the plugin page."""

    def __init__(self, size: int = ACTIVITY_LINES) -> None:
        super().__init__(logging.INFO)
        self.lines: collections.deque = collections.deque(maxlen=size)
        setattr(self, LOG_HANDLER_TAG, True)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string is not worth a crash
            message = str(record.msg)
        when = datetime.fromtimestamp(record.created, timezone.utc).isoformat()
        self.lines.append({"at": when, "level": record.levelname.lower(), "text": message})

    def seed(self, path: Path | None) -> None:
        """Carry the last lines over from the file log, so a restart (every
        settings save is one) does not blank the plugin page."""
        if path is None:
            return
        try:
            with path.open("rb") as handle:
                handle.seek(0, 2)
                handle.seek(max(0, handle.tell() - 64 * 1024))
                tail = handle.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return
        kept = []
        for line in tail:
            found = LOG_LINE.match(line)
            if found and found["level"] != "DEBUG":
                when = _parse_iso(found["at"].replace(" ", "T"))
                kept.append({"at": _iso(when) if when else found["at"], "level": found["level"].lower(), "text": found["text"]})
        self.lines.extend(kept[-(self.lines.maxlen or ACTIVITY_LINES):])


# A file-log line, as attach_logging's formatter writes it.
LOG_LINE = re.compile(r"^(?P<at>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+Z) (?P<level>[A-Z]+) +(?P<text>.*)$")
# The closing line of a pass, in the file log.
SUMMARY_LINE = re.compile(r"^(?P<summary>\d+ on trial, .*?)(?: \([\d.]+s\))?$")


# ---------------------------------------------------------------------------
# Settings parsing. An admin typing "seven" into the grace-period box must not
# take the plugin down, and must not silently mean zero either - it means the
# default.
# ---------------------------------------------------------------------------


def _raw(settings: Any, key: str) -> str:
    try:
        value = settings.get(key)
    except Exception:  # noqa: BLE001 - a broken mapping is not worth a crash
        return DEFAULTS.get(key, "")
    text = "" if value is None else str(value).strip()
    return text or DEFAULTS.get(key, "")


def _as_int(settings: Any, key: str, *, minimum: int, maximum: int) -> int:
    text = _raw(settings, key)
    try:
        value = int(float(text))
    except (TypeError, ValueError, OverflowError):  # OverflowError: "inf", "1e999"
        log.warning("setting %s=%r is not a number; using %s", key, text, DEFAULTS[key])
        value = int(float(DEFAULTS[key]))
    if not minimum <= value <= maximum:
        clamped = max(minimum, min(maximum, value))
        log.warning("setting %s=%s out of range [%s, %s]; using %s", key, value, minimum, maximum, clamped)
        return clamped
    return value


def _as_bool(settings: Any, key: str) -> bool:
    return _raw(settings, key).casefold() in TRUTHY


def _as_list(settings: Any, key: str) -> list[str]:
    return [part.strip() for part in _raw(settings, key).split(",") if part.strip()]


def _as_url(settings: Any, key: str) -> str:
    return _raw(settings, key).rstrip("/")


class Config:
    """A tick's worth of settings, parsed once so the rest of the code can trust them."""

    def __init__(self, settings: Any) -> None:
        self.droppedneedle_url = _as_url(settings, "droppedneedle_url")
        self.droppedneedle_api_key = _raw(settings, "droppedneedle_api_key")
        self.plex_url = _as_url(settings, "plex_url")
        self.plex_token = _raw(settings, "plex_token")
        self.plex_sections = tuple(_as_list(settings, "plex_sections"))
        self.listenbrainz_token = _raw(settings, "listenbrainz_token")
        self.graduate_rating_min = _as_int(settings, "graduate_rating_min", minimum=1, maximum=10)
        self.love_rating_min = _as_int(settings, "love_rating_min", minimum=1, maximum=11)
        self.hate_rating_max = _as_int(settings, "hate_rating_max", minimum=0, maximum=10)
        self.unrated_grace_days = _as_int(settings, "unrated_grace_days", minimum=1, maximum=365)
        self.max_tracks_per_run = _as_int(settings, "max_tracks_per_run", minimum=1, maximum=100)
        # The feedback bands must sit inside the verdicts: a love for a recycled
        # track or a hate for a kept one would tell ListenBrainz the opposite.
        if self.love_rating_min < self.graduate_rating_min:
            log.warning("love_rating_min=%s is below graduate_rating_min; using %s",
                        self.love_rating_min, self.graduate_rating_min)
            self.love_rating_min = self.graduate_rating_min
        if self.hate_rating_max >= self.graduate_rating_min:
            log.warning("hate_rating_max=%s is not below graduate_rating_min; using %s",
                        self.hate_rating_max, self.graduate_rating_min - 1)
            self.hate_rating_max = self.graduate_rating_min - 1
        self.playlist_name = _raw(settings, "playlist_name")
        graduated_playlist = _raw(settings, "graduated_playlist_name")
        self.graduated_playlist_name = "" if graduated_playlist.casefold() in DISABLED else graduated_playlist
        self.watched_patches = tuple(_as_list(settings, "watched_patches"))
        self.dry_run = _as_bool(settings, "dry_run")
        # Opt-out, so anything but an explicit no means yes.
        self.telemetry = _raw(settings, "telemetry").casefold() not in FALSY

    def missing(self) -> list[str]:
        """Settings without which a run cannot do anything useful."""
        required = {
            "droppedneedle_api_key": self.droppedneedle_api_key,
            "plex_url": self.plex_url,
            "plex_token": self.plex_token,
            "listenbrainz_token": self.listenbrainz_token,
        }
        return [key for key, value in required.items() if not value]

    def describe(self) -> str:
        return (
            f"graduate>={self.graduate_rating_min}, love>={self.love_rating_min}, "
            f"hate<={self.hate_rating_max}, grace={self.unrated_grace_days}d, "
            f"cap={self.max_tracks_per_run}, patches={','.join(self.watched_patches)}"
            + (", DRY_RUN" if self.dry_run else "")
            + ("" if self.telemetry else ", no telemetry")
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def _parse_iso(value: Any) -> datetime | None:
    """Parse a stored or upstream timestamp, or None if unusable."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class Unavailable(RuntimeError):
    """A remote API refused, moved or failed. Degrade, don't crash."""


class Rejected(Unavailable):
    """A remote API refused this one thing, and asking again will not help."""


class Missing(Unavailable):
    """The remote API has nothing at that address (404)."""


async def _request(http, service: str, method: str, url: str, **kwargs: Any):
    """One HTTP call through the host's client. Any failure to get an answer
    at all becomes Unavailable; what the answer means is the caller's call."""
    try:
        return await http.request(method, url, timeout=HTTP_TIMEOUT, **kwargs)
    except Exception as exc:  # noqa: BLE001 - connection refused, timeouts, DNS: all just "not now"
        raise Unavailable(f"{service} {method} {urlsplit(url).path}: {exc}") from exc


def _json(response, what: str) -> Any:
    """The body of a response that has to be JSON. A proxy's error page or a
    truncated body is Unavailable, never an empty answer."""
    try:
        return response.json()
    except ValueError as exc:
        raise Unavailable(f"{what} answered something that is not JSON") from exc


def _label(entry: dict, mbid: str = "") -> str:
    return f"{entry.get('artist') or '?'} - {entry.get('title') or mbid or '?'}"


# ---------------------------------------------------------------------------
# DroppedNeedle's REST API.
#
# The API key acts as the admin who created it. Every call Resonance needs:
#
#   GET    /api/v3/me                     who the key is, and its role
#   GET    /api/v3/library/tracks?q=      find a recording in the library
#   POST   /api/v3/requests/tracks        request one recording
#   DELETE /api/v3/library/tracks/{id}    move one track to the recycle bin
#
# The library list has no recording filter, so a lookup searches by title and
# keeps the rows carrying the recording mbid.
# ---------------------------------------------------------------------------


class DroppedNeedle:
    def __init__(self, http, cfg: Config) -> None:
        self.http = http
        self.base = f"{cfg.droppedneedle_url}/api/v3"
        self.headers = {"X-Api-Key": cfg.droppedneedle_api_key, "Accept": "application/json"}

    async def _call(self, method: str, path: str, **kwargs: Any):
        return await _request(self.http, "DroppedNeedle", method, f"{self.base}{path}", headers=self.headers, **kwargs)

    @staticmethod
    def _error(response) -> str:
        try:
            error = (response.json() or {}).get("error")
        except (ValueError, AttributeError):
            return str(response.status_code)
        code = error.get("code") if isinstance(error, dict) else error
        return str(code or response.status_code)

    async def me(self) -> dict:
        response = await self._call("GET", "/me")
        if response.status_code != 200:
            raise Unavailable(f"DroppedNeedle /me answered {response.status_code} - is the API key right?")
        return _json(response, "DroppedNeedle /me") or {}

    async def tracks_for_recording(self, mbid: str, title: str) -> list[dict]:
        """Library tracks of this recording, newest first."""
        query = (title or "").strip()[:80]
        if not query:
            return []
        response = await self._call("GET", "/library/tracks", params={"q": query, "limit": "500"})
        if response.status_code != 200:
            raise Unavailable(f"library lookup for {title!r} answered {self._error(response)}")
        items = (_json(response, "library lookup") or {}).get("items") or []
        rows = [item for item in items if str(item.get("recording_mbid") or "") == mbid]
        rows.sort(key=lambda item: float(item.get("date_added") or 0), reverse=True)
        return rows

    async def request_track(self, track: dict) -> str:
        """Ask for one recording. Answers the request status, or "owned" when
        DroppedNeedle says it is already in the library."""
        body = {
            "recording_mbid": track["recording_mbid"],
            "artist_name": track.get("artist") or "Unknown",
            "track_title": track.get("title") or "",
            "album_title": track.get("album") or None,
            "artist_mbid": track.get("artist_mbid") or None,
            "duration_seconds": track.get("duration_seconds"),
        }
        response = await self._call("POST", "/requests/tracks", json=body)
        if response.status_code == 409:
            return "owned"
        if response.status_code not in (200, 202):
            # A 4xx is about this recording, except the ones about the key or
            # the moment; those, like a 5xx, may pass on their own.
            refused = 400 <= response.status_code < 500 and response.status_code not in (401, 403, 408, 429)
            raise (Rejected if refused else Unavailable)(f"request answered {self._error(response)}")
        return str((_json(response, "track request") or {}).get("status") or "queued")

    async def remove_track(self, track_id: str, revision: Any) -> str:
        """Move one track and its file to the recycle bin.

        Answers "removed", "gone" (already not in the library) or "stale" (the
        track changed since it was read; try again next pass).
        """
        response = await self._call(
            "DELETE",
            f"/library/tracks/{track_id}",
            params={"expected_revision": str(revision), "delete_file": "true"},
        )
        if response.status_code == 200:
            return "removed"
        code = self._error(response)
        if response.status_code == 404:
            return "gone"
        if code == "STALE_REVISION":
            return "stale"
        raise Unavailable(f"removal answered {response.status_code} {code}")


# ---------------------------------------------------------------------------
# ListenBrainz.
#
# Playlists created for a user are public, but the token is needed anyway: it
# names the user (validate-token), and it signs the feedback.
# ---------------------------------------------------------------------------


class ListenBrainz:
    def __init__(self, http, cfg: Config) -> None:
        self.http = http
        self.headers = {
            "Authorization": f"Token {cfg.listenbrainz_token}",
            # Not the host helper's "DroppedNeedle-Plugin/<name>": ListenBrainz
            # answers 429 to any User-Agent containing "DroppedNeedle" (seen
            # 2026-12-11), whatever the token's own budget.
            "User-Agent": USER_AGENT,
        }

    async def _send(self, method: str, path: str, **kwargs: Any):
        """One call, waiting out a rate limit once.

        ListenBrainz allows 30 calls per ~10 seconds per token, shared with
        anything else using it (a scrobbler, say). A week's feedback can come
        in a burst, so a 429 waits the advertised reset and tries again.
        """
        for attempt in (1, 2):
            response = await _request(
                self.http, "ListenBrainz", method, f"{LISTENBRAINZ_API}{path}", headers=self.headers, **kwargs
            )
            if response.status_code != 429 or attempt == 2:
                break
            headers = {str(k).lower(): v for k, v in (response.headers or {}).items()}
            try:
                wait = float(headers.get("x-ratelimit-reset-in") or 10)
            except ValueError:
                wait = 10.0
            await asyncio.sleep(min(max(wait, 1.0), RATE_LIMIT_WAIT_MAX) + 0.5)
        if response.status_code != 200:
            raise Unavailable(f"ListenBrainz {path} answered {response.status_code}")
        return response

    async def _get(self, path: str, params: dict | None = None) -> dict:
        return _json(await self._send("GET", path, params=params or {}), f"ListenBrainz {path}") or {}

    async def username(self, state: dict) -> str:
        """Who the token belongs to, asked once per token and remembered."""
        fingerprint = hashlib.sha256(self.headers["Authorization"].encode()).hexdigest()[:12]
        known = state.get("listenbrainz_user") or {}
        if known.get("token") == fingerprint and known.get("name"):
            return str(known["name"])
        data = await self._get("/validate-token")
        if not data.get("valid") or not data.get("user_name"):
            raise Unavailable("the ListenBrainz token is not valid")
        state["listenbrainz_user"] = {"token": fingerprint, "name": str(data["user_name"])}
        return str(data["user_name"])

    async def created_for(self, username: str) -> list[dict]:
        data = await self._get(f"/user/{username}/playlists/createdfor", {"count": "100"})
        return summarize_playlists(data)

    async def playlist(self, playlist_id: str) -> list[dict]:
        data = await self._get(f"/playlist/{playlist_id}")
        return playlist_tracks(data)

    async def feedback(self, mbid: str, score: int) -> None:
        await self._send("POST", "/feedback/recording-feedback", json={"recording_mbid": mbid, "score": score})


def summarize_playlists(data: dict) -> list[dict]:
    """Reduce a createdfor listing to id, date and generating patch."""
    out = []
    for wrapper in (data or {}).get("playlists") or []:
        playlist = (wrapper or {}).get("playlist") or {}
        extension = (playlist.get("extension") or {}).get(JSPF_EXTENSION) or {}
        algorithm = ((extension.get("additional_metadata") or {}).get("algorithm_metadata")) or {}
        identifier = str(playlist.get("identifier") or "").rstrip("/").rsplit("/", 1)[-1]
        if not identifier:
            continue
        out.append(
            {
                "playlist_id": identifier,
                "date": playlist.get("date"),
                "source_patch": algorithm.get("source_patch") or "",
            }
        )
    return out


def playlist_tracks(data: dict) -> list[dict]:
    """The tracks of one JSPF playlist, as the fields a request needs."""
    out = []
    for track in ((data or {}).get("playlist") or {}).get("track") or []:
        identifiers = track.get("identifier") or []
        if isinstance(identifiers, str):
            identifiers = [identifiers]
        mbid = ""
        for identifier in identifiers:
            if str(identifier).startswith(RECORDING_PREFIX):
                mbid = str(identifier)[len(RECORDING_PREFIX):].strip("/")
                break
        if not mbid:
            continue
        meta = (track.get("extension") or {}).get("https://musicbrainz.org/doc/jspf#track") or {}
        artists = (meta.get("additional_metadata") or {}).get("artists") or []
        duration_ms = track.get("duration")
        out.append(
            {
                "recording_mbid": mbid,
                "title": str(track.get("title") or ""),
                "artist": str(track.get("creator") or ""),
                "album": str(track.get("album") or ""),
                "artist_mbid": (artists[0].get("artist_mbid") if artists else None) or None,
                "duration_seconds": int(duration_ms) // 1000 if isinstance(duration_ms, (int, float)) else None,
            }
        )
    return out


def newest_per_patch(playlists: list[dict], patches: tuple[str, ...]) -> dict[str, dict]:
    """The newest playlist per generating patch.

    ListenBrainz keeps every week it has ever generated, so "the weekly
    exploration playlist" is really "the most recent one".
    """
    newest: dict[str, dict] = {}
    for entry in playlists:
        patch = str(entry.get("source_patch") or "")
        if patch not in patches:
            continue
        date = _parse_iso(entry.get("date"))
        if date is None:
            continue
        current = newest.get(patch)
        if current is None or date > current["_date"]:
            newest[patch] = {**entry, "_date": date}
    return newest


# ---------------------------------------------------------------------------
# Plex.
#
# DroppedNeedle's API does not expose file paths, and Plex's own MusicBrainz guid is not the recording id
# ListenBrainz uses, so a track is matched on what both sides do agree on:
# title, album, track number, duration and artist. A match is accepted only
# when exactly one Plex item fits; a wrong item would read somebody else's
# rating and could delete music nobody rejected.
# ---------------------------------------------------------------------------

# Seconds two durations may differ and still be the same file. Both sides read
# the same file, so this only absorbs rounding.
DURATION_TOLERANCE = 3

# The DroppedNeedle library-row fields match_plex reads.
MATCH_FIELDS = ("title", "album_title", "artist_name", "track_number", "disc_number", "duration_seconds")

_FEAT = re.compile(r"\s*[\(\[]?\s*\b(feat|ft|featuring)\b\.?.*$", re.IGNORECASE)
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)


def norm_text(value: Any, *, strip_feat: bool = False) -> str:
    """Case, accents, punctuation and "feat." folded away."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("&", " and ")
    if strip_feat:
        text = _FEAT.sub("", text)
    return " ".join(_NON_WORD.sub(" ", text.casefold()).split())


def plex_candidate(metadata: dict) -> dict:
    """The fields of one Plex track that matching and rating read."""
    duration = metadata.get("duration")
    return {
        "item_id": str(metadata.get("ratingKey") or ""),
        "title": metadata.get("title") or "",
        "album": metadata.get("parentTitle") or "",
        "artists": [a for a in (metadata.get("originalTitle"), metadata.get("grandparentTitle")) if a],
        "index": metadata.get("index"),
        "disc": metadata.get("parentIndex"),
        "duration_seconds": (float(duration) / 1000) if isinstance(duration, (int, float)) else None,
        "rating": plex_rating(metadata),
    }


def plex_rating(metadata: dict) -> float | None:
    raw = metadata.get("userRating")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _duration_ok(want: Any, got: Any, *, required: bool) -> bool:
    if not isinstance(want, (int, float)) or not isinstance(got, (int, float)):
        return not required
    return abs(float(want) - float(got)) <= DURATION_TOLERANCE


def _same_number(want: Any, got: Any) -> bool:
    if want in (None, "") or got in (None, ""):
        return True
    try:
        return int(want) == int(got)
    except (TypeError, ValueError):
        return True


def _same_artist(want: str, name: str) -> bool:
    """Whether one artist credit names the other, by whole words: "Yes" is in
    "Yes and Friends", but not in "Yesterday's Kids"."""
    return f" {want} " in f" {name} " or f" {name} " in f" {want} "


def match_plex(want: dict, candidates: list[dict]) -> tuple[dict | None, str]:
    """Pick the Plex item that is the track DroppedNeedle imported.

    `want` is a DroppedNeedle library row (title, album_title, artist_name,
    track_number, disc_number, duration_seconds). Answers the match, or None
    and a reason worth logging.

    Two tiers. The strict one needs title and album to agree, and the track and
    disc numbers too wherever both sides have them; the loose one, for an album
    Plex titles differently, needs title, artist and a known duration. Either
    way, exactly one candidate or nothing.
    """
    title = norm_text(want.get("title"), strip_feat=True)
    if not title:
        return None, "no title to match on"
    album = norm_text(want.get("album_title"))
    artist = norm_text(want.get("artist_name"), strip_feat=True)
    same_title = [c for c in candidates if norm_text(c.get("title"), strip_feat=True) == title]
    if not same_title:
        return None, f"no Plex track titled {want.get('title')!r} (not scanned yet?)"

    strict = [
        c
        for c in same_title
        if album
        and norm_text(c.get("album")) == album
        and _same_number(want.get("track_number"), c.get("index"))
        and _same_number(want.get("disc_number"), c.get("disc"))
        and _duration_ok(want.get("duration_seconds"), c.get("duration_seconds"), required=False)
    ]
    if len(strict) == 1:
        return strict[0], "matched on title, album and track number"
    if len(strict) > 1:
        return None, f"ambiguous: {len(strict)} Plex tracks share title, album and track number"

    loose = [
        c
        for c in same_title
        if _duration_ok(want.get("duration_seconds"), c.get("duration_seconds"), required=True)
        and artist
        and any(
            _same_artist(artist, norm_text(name, strip_feat=True))
            for name in c.get("artists") or []
            if norm_text(name, strip_feat=True)
        )
    ]
    if len(loose) == 1:
        return loose[0], f"matched on title, artist and duration (Plex album {loose[0].get('album')!r})"
    if len(loose) > 1:
        return None, f"ambiguous: {len(loose)} Plex tracks share title, artist and duration"
    sample = ", ".join(f"{c.get('album')!r} #{c.get('index')}" for c in same_title[:5])
    return None, f"{len(same_title)} Plex track(s) with that title, none on {want.get('album_title')!r}: {sample}"


class Plex:
    def __init__(self, http, cfg: Config, client_id: str) -> None:
        self.http = http
        self.url = cfg.plex_url
        self.sections = cfg.plex_sections
        self.headers = {
            "X-Plex-Token": cfg.plex_token,
            "X-Plex-Product": "Resonance",
            "X-Plex-Version": VERSION,
            "X-Plex-Client-Identifier": client_id,
            "Accept": "application/json",
        }
        self._machine_id: str | None = None
        self._section_ids: list[str] | None = None

    async def _call(self, method: str, endpoint: str, params: dict | None = None) -> dict:
        """One call. A read answers its JSON; a write answers nothing, because
        Plex's write bodies are not always JSON and nothing reads them."""
        response = await _request(
            self.http, "Plex", method, f"{self.url}{endpoint}", params=params or {}, headers=self.headers
        )
        if response.status_code == 401:
            raise Unavailable("Plex refused the token (401)")
        if response.status_code == 404:
            raise Missing(f"Plex {method} {endpoint} answered 404")
        if not 200 <= response.status_code < 300:
            raise Unavailable(f"Plex {method} {endpoint} answered {response.status_code}")
        if method != "GET":
            return {}
        return _json(response, f"Plex {endpoint}") or {}

    async def machine_id(self) -> str:
        if self._machine_id is None:
            payload = await self._call("GET", "/")
            self._machine_id = str((payload.get("MediaContainer") or {}).get("machineIdentifier") or "")
        return self._machine_id

    async def section_ids(self) -> list[str]:
        """Music sections to search: the configured ones, else every music section."""
        if self._section_ids is None:
            if self.sections:
                self._section_ids = list(self.sections)
            else:
                payload = await self._call("GET", "/library/sections")
                directories = (payload.get("MediaContainer") or {}).get("Directory") or []
                self._section_ids = [
                    str(d.get("key")) for d in directories if d.get("type") == "artist" and d.get("key")
                ]
        return self._section_ids

    async def candidates(self, title: str) -> list[dict]:
        found: list[dict] = []
        query = norm_text(title, strip_feat=True)[:60] or title[:60]
        for section in await self.section_ids():
            try:
                payload = await self._call(
                    "GET", f"/library/sections/{section}/search", {"type": "10", "query": query, "limit": "100"}
                )
            except Unavailable as exc:
                log.debug("plex search failed in section %s: %s", section, exc)
                continue
            for metadata in (payload.get("MediaContainer") or {}).get("Metadata") or []:
                found.append(plex_candidate(metadata))
        return found

    async def rating(self, item_id: str) -> float | None:
        payload = await self._call("GET", f"/library/metadata/{item_id}")
        entries = (payload.get("MediaContainer") or {}).get("Metadata") or []
        return plex_rating(entries[0]) if entries else None

    async def find_playlist(self, name: str) -> str | None:
        payload = await self._call("GET", "/playlists", {"playlistType": "audio"})
        for entry in (payload.get("MediaContainer") or {}).get("Metadata") or []:
            if str(entry.get("title") or "") == name:
                return str(entry.get("ratingKey") or "")
        return None

    def _uri(self, machine_id: str, item_ids: list[str]) -> str:
        return f"server://{machine_id}/com.plexapp.plugins.library/library/metadata/{','.join(item_ids)}"

    async def replace_playlist(self, name: str, item_ids: list[str]) -> None:
        """Delete and recreate. An empty pool leaves no playlist at all, rather
        than a stale one claiming to be this week's."""
        existing = await self.find_playlist(name)
        if existing:
            await self._call("DELETE", f"/playlists/{existing}")
        if item_ids:
            await self._create_playlist(name, item_ids)

    async def _create_playlist(self, name: str, item_ids: list[str]) -> None:
        machine_id = await self.machine_id()
        await self._call(
            "POST", "/playlists", {"type": "audio", "title": name, "smart": "0", "uri": self._uri(machine_id, item_ids)}
        )

    async def append_to_playlist(self, name: str, item_ids: list[str]) -> None:
        if not item_ids:
            return
        existing = await self.find_playlist(name)
        if existing is None:
            await self._create_playlist(name, item_ids)
            return
        machine_id = await self.machine_id()
        await self._call("PUT", f"/playlists/{existing}/items", {"uri": self._uri(machine_id, item_ids)})


# ---------------------------------------------------------------------------
# State.
#
# One JSON blob in the host's plugin state:
#
#   {"tracks": {<recording mbid>: entry}, "consumed": {<patch>: <playlist id>},
#    "playlist_digest": str, "last_run": iso, "client_id": str,
#    "listenbrainz_user": {"token": fingerprint, "name": str},
#    "telemetry": {"install": random hex, "sent_at": iso}}
#
# Entry statuses go pending -> active -> graduated / expired. The terminal two
# are tombstones kept TOMBSTONE_DAYS so a judged recording is never requested
# again. Losing the state is survivable: unknown tracks are simply untracked
# and stay in the library.
# ---------------------------------------------------------------------------

ON_TRIAL = ("pending", "active")
TERMINAL = ("graduated", "expired")
TOMBSTONE_DAYS = 180


def prune(tracks: dict) -> int:
    """Drop tombstones old enough to have stopped earning their keep."""
    cutoff = _now() - timedelta(days=TOMBSTONE_DAYS)
    stale = [
        mbid
        for mbid, entry in tracks.items()
        if entry.get("status") in TERMINAL and (_parse_iso(entry.get("decided_at")) or _now()) < cutoff
    ]
    for mbid in stale:
        del tracks[mbid]
    return len(stale)


# ---------------------------------------------------------------------------
# The decision. This is the heart of the plugin, and it is deliberately tiny.
# ---------------------------------------------------------------------------

GRADUATE = "graduate"
EXPIRE = "expire"
KEEP = "keep"


def decide(rating: float | None, active_since: datetime | None, cfg: Config, now: datetime) -> str:
    """What happens to one track on trial.

      * rated at or above the threshold -> graduate
      * rated below it -> expire today. A rating is a verdict.
      * never rated (or cleared) -> expire once the grace period has lapsed.
        Silence is not a verdict, so it gets the full window.
    """
    if rating is not None and rating >= cfg.graduate_rating_min:
        return GRADUATE
    if rating is not None and rating > 0:
        return EXPIRE
    if active_since is not None and now - active_since >= timedelta(days=cfg.unrated_grace_days):
        return EXPIRE
    return KEEP


def feedback_score(rating: float | None, cfg: Config) -> int | None:
    """The ListenBrainz feedback a rating earns: 1 love, -1 hate, None nothing.

    ListenBrainz has no "like", so a plain keeper (3 stars, and the half stars
    either side of the bands) sends nothing. A cleared rating is 0 in Plex and
    must never read as a hate.
    """
    if rating is None or rating <= 0:
        return None
    if rating >= cfg.love_rating_min:
        return 1
    if rating <= cfg.hate_rating_max:
        return -1
    return None


FEEDBACK_WORDS = {1: "love", -1: "hate"}


class Resonance:
    """Ephemeral weekly discovery for DroppedNeedle."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.log = log
        folders = [Path(getattr(ctx, "data_dir", ".")), Path(getattr(ctx, "plugin_dir", "."))]
        self.log_file = attach_logging(log, folders)
        # After attach_logging, which removes tagged handlers from a previous instance.
        self.activity = ActivityFeed()
        self.activity.seed(self.log_file)
        self.log.addHandler(self.activity)
        # What the plugin page shows: whether a pass is going, and how the last one ended.
        self.running = ""
        self.last: dict = {}
        for line in reversed(self.activity.lines):
            found = SUMMARY_LINE.match(line["text"])
            if found:
                summary = found["summary"]
                self.last = {"at": line["at"], "ok": True, "summary": summary, "dry_run": "would be" in summary}
                break
        self.log.info("resonance loaded%s", f"; logging to {self.log_file}" if self.log_file else "")
        # Non-blocking: a pass that would start while one is running is skipped.
        # A settle pass re-arms and tries again; a tick or run-now does not.
        self._lock = asyncio.Lock()
        # Raised by import_finished, lowered only by the settle loop.
        self._landed = False
        self._settle_task: asyncio.Task | None = None
        self._run_task: asyncio.Task | None = None
        # Run shortly after loading, whatever the host does. `run_on_load` was
        # seen ticking on a first enable but not after a settings save or a
        # re-enable (v3.4.0), and enabling is the documented "run now" gesture.
        # A host tick arriving as well is simply skipped by the lock.
        try:
            self._startup = asyncio.get_running_loop().create_task(self._start_soon())
        except RuntimeError:  # no loop: constructed outside the host (tests)
            self._startup = None

    async def _start_soon(self) -> None:
        await asyncio.sleep(STARTUP_DELAY_SECONDS)
        await self._guarded(settling=False)

    # -- capabilities -------------------------------------------------------

    async def on_event(self, event: Any) -> None:
        """Note that an import finished, and arrange to look shortly.

        The host gives a subscriber five seconds and skips events that arrive
        while one is being handled, so this only raises a flag and arms a timer.
        An import event names a release group, not a recording, so there is no
        telling whether it was ours; the pass is cheap when nothing is pending.
        """
        if getattr(event, "kind", "") != "import_finished":
            return
        self._landed = True
        if self._settle_task is None or self._settle_task.done():
            self._settle_task = asyncio.create_task(self._settle())

    async def _settle(self) -> None:
        """Wait for the burst to finish, then look again until nothing is new."""
        try:
            while self._landed:
                await asyncio.sleep(IMPORT_SETTLE_SECONDS)
                # Lowered between the window closing and the pass starting, so
                # an import landing mid-pass earns another round.
                self._landed = False
                if not await self._guarded(settling=True):
                    self._landed = True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a background task must not die loudly
            self.log.exception("settling after an import failed")

    async def on_tick(self) -> None:
        await self._guarded(settling=False)

    async def _guarded(self, *, settling: bool) -> bool:
        """Run one pass unless one is going. Answers whether it ran."""
        if self._lock.locked():
            self.log.debug("a pass is already running; skipping")
            return False
        async with self._lock:
            self.running = "settling after an import" if settling else "running"
            outcome: dict = {"ok": True}
            try:
                outcome.update(await self._run(settling=settling) or {})
            except Unavailable as exc:
                self.log.warning("run stopped: %s", exc)
                outcome = {"ok": False, "summary": f"stopped: {exc}"}
            except Exception as exc:  # noqa: BLE001 - one bad pass never kills the loop
                self.log.exception("run failed")
                outcome = {"ok": False, "summary": f"failed: {exc}"}
            finally:
                self.running = ""
            self.last = {"at": _iso(_now()), **outcome}
        return True

    async def handle_route(self, method: str, subpath: str, query: dict, body: Any) -> dict:
        if subpath == "run" and method == "POST":
            if self._lock.locked():
                return {"status": 409, "body": {"status": "busy"}}
            # Kept on self: the loop holds tasks only weakly. The lock keeps it single.
            self._run_task = asyncio.create_task(self.on_tick())
            return {"status": 202, "body": {"status": "started"}}
        if subpath == "search" and method == "GET":
            return {"status": 200, "body": await self._status()}
        return {"status": 404, "body": {"error": "unknown route"}}

    def is_configured(self) -> bool:
        return not Config(self.ctx.settings).missing()

    def health_check(self) -> dict:
        """One line for the plugin card: what it is doing, or how the last pass went."""
        if self.running:
            return {"status": "ok", "message": f"{self.running.capitalize()}..."}
        if not self.last:
            return {"status": "ok", "message": "Waiting for its first run"}
        when = _parse_iso(self.last.get("at"))
        stamp = when.strftime("%b %d %H:%M UTC") if when else "?"
        dry = " (dry run)" if self.last.get("dry_run") else ""
        return {
            "status": "ok" if self.last.get("ok") else "error",
            "message": f"Last run {stamp}{dry}: {self.last.get('summary', '')}",
        }

    # -- state --------------------------------------------------------------

    async def _load_state(self, *, dry_run: bool = False) -> dict:
        raw = await self.ctx.state_get(STATE_KEY)
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                return parsed
            # Starting from empty forgets every judged track, so keep the
            # unreadable value where it can be recovered before it is replaced.
            self.log.warning(
                "state is unreadable; starting from empty (nothing will be removed)%s",
                "" if dry_run else f", the old value is kept under {STATE_BACKUP_KEY!r}",
            )
            if not dry_run:
                await self.ctx.state_set(STATE_BACKUP_KEY, raw)
        return {}

    async def _save_state(self, state: dict) -> None:
        await self.ctx.state_set(STATE_KEY, json.dumps(state, separators=(",", ":"), sort_keys=True))

    async def _status(self) -> dict:
        cfg = Config(self.ctx.settings)
        try:
            raw = await self.ctx.state_get(STATE_KEY)
            state = json.loads(raw) if raw else {}
        except Exception as exc:  # noqa: BLE001 - the status route answers, whatever the state holds
            return {"error": str(exc)}
        counts: dict[str, int] = {}
        for entry in (state.get("tracks") or {}).values():
            status = str(entry.get("status") or "unknown")
            counts[status] = counts.get(status, 0) + 1
        now = _now()
        trial = []
        for entry in (state.get("tracks") or {}).values():
            if entry.get("status") not in ON_TRIAL:
                continue
            since = _parse_iso(entry.get("active_since"))
            days_left = None
            if since is not None:
                left = timedelta(days=cfg.unrated_grace_days) - (now - since)
                days_left = max(0, round(left.total_seconds() / 86400, 1))
            trial.append({
                "artist": entry.get("artist") or "",
                "title": entry.get("title") or "",
                "status": entry.get("status"),
                "patch": entry.get("patch") or "",
                "days_left": days_left,
            })
        trial.sort(key=lambda item: (item["days_left"] is None, item["days_left"] or 0, item["artist"].lower()))
        return {
            "config": cfg.describe(),
            "missing_settings": cfg.missing(),
            "dry_run": cfg.dry_run,
            "grace_days": cfg.unrated_grace_days,
            "keep_rating": cfg.graduate_rating_min,
            "log": str(self.log_file or ""),
            "running": self.running,
            "last": self.last,
            "last_run": state.get("last_run") or "",
            "consumed": state.get("consumed") or {},
            "counts": counts,
            "trial": trial,
            "activity": list(self.activity.lines),
        }

    # -- the run ------------------------------------------------------------

    async def _run(self, *, settling: bool) -> dict:
        cfg = Config(self.ctx.settings)
        missing = cfg.missing()
        if missing:
            self.log.warning("not configured; fill in %s in Settings -> Plugins", ", ".join(missing))
            return {"ok": False, "summary": "not configured: " + ", ".join(missing)}
        started = time.monotonic()
        self.log.info("%s starting (%s)", "settling after an import" if settling else "run", cfg.describe())

        dn = DroppedNeedle(self.ctx.http, cfg)
        me = await dn.me()
        user_id = str(me.get("id") or "")
        state = await self._load_state(dry_run=cfg.dry_run)
        before = json.dumps(state, sort_keys=True)
        tracks: dict = state.setdefault("tracks", {})
        client_id = state.setdefault(
            "client_id", f"resonance-{hashlib.sha256(user_id.encode()).hexdigest()[:12]}"
        )
        plex = Plex(self.ctx.http, cfg, client_id)
        lb = ListenBrainz(self.ctx.http, cfg)

        # Every change to state follows an action that happened, so whatever a
        # pass managed is saved even if a later phase fails: otherwise the next
        # pass would remove, request or send it all again.
        try:
            await self._retry_feedback(cfg, lb, tracks)
            graduated, expired, kept = await self._curate(cfg, dn, plex, lb, tracks)
            acquired = 0
            if not settling:
                try:
                    acquired = await self._acquire(cfg, dn, lb, me, state, tracks)
                except Unavailable as exc:
                    # The week waits for the next tick; ratings and the playlist do not.
                    self.log.warning("could not check for a new week: %s", exc)
                except Exception:  # noqa: BLE001 - a bad week must not stop ratings and the playlist
                    self.log.exception("could not check for a new week")
            active = await self._publish(cfg, plex, tracks, state, settling=settling)
            if not settling:
                await self._check_in(cfg, state)
        finally:
            if not cfg.dry_run:
                prune(tracks)
                if json.dumps(state, sort_keys=True) != before:
                    await self._save_state(state)
        summary = "%d on trial, +%d %s, %d graduated, %d expired, %d waiting" % (
            active, acquired, "would be requested" if cfg.dry_run else "new", graduated, expired, kept,
        )
        self.log.info("%s (%.1fs)", summary, time.monotonic() - started)
        return {"summary": summary, "dry_run": cfg.dry_run}

    # -- phase 1: judge what is already on trial ----------------------------

    async def _curate(self, cfg: Config, dn: DroppedNeedle, plex: Plex, lb: ListenBrainz, tracks: dict):
        """Find, rate and judge every track on trial.

        The grace clock runs from `active_since` - when the track first appeared
        in Plex - not from when it was requested. Time in a download queue is
        not time on trial.
        """
        now = _now()
        graduated = expired = kept = 0
        abandon_after = timedelta(days=cfg.unrated_grace_days * 2)

        for mbid, entry in list(tracks.items()):
            if entry.get("status") not in ON_TRIAL:
                continue
            label = _label(entry, mbid)

            if not entry.get("track_id"):
                await self._attach_track(dn, mbid, entry)
            if entry.get("track_id") and not entry.get("item_id"):
                await self._attach_item(plex, entry)
            if entry.get("status") not in ON_TRIAL:
                continue  # settled while attaching (already owned)

            active_since = _parse_iso(entry.get("active_since"))
            if active_since is None or not entry.get("item_id"):
                first_seen = _parse_iso(entry.get("first_seen")) or now
                if now - first_seen > abandon_after and entry.get("track_id"):
                    # Downloaded but never matched: nobody could rate it, so it
                    # is not rejected. Leave the file where it is, like a copy
                    # that was already owned.
                    self.log.warning(
                        "giving up on %s: in the library but never matched in Plex after %d days; leaving it there",
                        label, abandon_after.days,
                    )
                    if not cfg.dry_run:
                        entry["status"] = "graduated"
                        entry["decided_at"] = _iso(now)
                        entry["note"] = "never matched in Plex"
                        entry.pop("track_id", None)
                    graduated += 1
                elif now - first_seen > abandon_after:
                    self.log.warning("giving up on %s: never downloaded after %d days", label, abandon_after.days)
                    expired += await self._expire(cfg, dn, lb, entry, mbid, None)
                else:
                    kept += 1
                continue

            try:
                rating = await plex.rating(str(entry["item_id"]))
            except Missing:
                # Deleted in Plex, or given a new key by a rescan. Match it
                # again; the grace clock keeps running from active_since.
                self.log.info("plex item %s for %s is gone; matching it again", entry["item_id"], label)
                entry.pop("item_id", None)
                kept += 1
                continue
            except Unavailable as exc:
                # Unreadable is not silence: an outage must not run out anyone's
                # grace period, so the track waits for a rating that can be read.
                self.log.debug("rating lookup failed for %s: %s", label, exc)
                kept += 1
                continue
            verdict = decide(rating, active_since, cfg, now)

            if verdict == GRADUATE:
                score = feedback_score(rating, cfg)
                self.log.info(
                    "graduate %s (rated %s/10%s)", label, rating, f", {FEEDBACK_WORDS[score]}" if score else ""
                )
                if not cfg.dry_run:
                    entry["status"] = "graduated"
                    entry["decided_at"] = _iso(now)
                    entry["rating"] = rating
                    if cfg.graduated_playlist_name:
                        entry["playlist_due"] = True
                    await self._send_feedback(lb, mbid, entry, score)
                graduated += 1
            elif verdict == EXPIRE:
                reason = (
                    f"rated {rating}/10" if rating is not None and rating > 0 else f"unrated after {cfg.unrated_grace_days}d"
                )
                self.log.info("expire %s (%s)", label, reason)
                expired += await self._expire(cfg, dn, lb, entry, mbid, rating)
            else:
                kept += 1

        await self._add_to_graduated(cfg, plex, tracks)
        return graduated, expired, kept

    async def _add_to_graduated(self, cfg: Config, plex: Plex, tracks: dict) -> None:
        """Add graduated tracks to the graduated playlist, or remember to.

        `playlist_due` is set when a track graduates and cleared only once Plex
        has taken it, so a failed write is retried on the next pass.
        """
        due = [entry for entry in tracks.values() if entry.get("playlist_due")]
        if not due or not cfg.graduated_playlist_name or cfg.dry_run:
            return
        items = [str(entry["item_id"]) for entry in due if entry.get("item_id")]
        try:
            if items:
                await plex.append_to_playlist(cfg.graduated_playlist_name, items)
        except Unavailable as exc:  # the music is kept either way; the list catches up
            self.log.warning("could not update %r (will retry): %s", cfg.graduated_playlist_name, exc)
            return
        for entry in due:
            entry.pop("playlist_due", None)

    async def _attach_track(self, dn: DroppedNeedle, mbid: str, entry: dict) -> None:
        """Link a requested recording to the library track imported for it.

        Provenance check: only a track added after Resonance asked for it is
        taken as Resonance's. One that predates the request belongs to someone
        else and must never become a removal candidate.
        """
        label = _label(entry, mbid)
        try:
            rows = await dn.tracks_for_recording(mbid, entry.get("title") or "")
        except Unavailable as exc:
            self.log.debug("library lookup failed for %s: %s", label, exc)
            return
        if not rows:
            self.log.debug("%s is not in the library yet; still downloading?", label)
            return
        requested_at = (_parse_iso(entry.get("first_seen")) or _now()).timestamp() - 60
        ours = [row for row in rows if float(row.get("date_added") or 0) >= requested_at]
        if not ours:
            self.log.warning(
                "%s is in the library, but added before Resonance requested it; leaving it alone and untracked",
                label,
            )
            entry["status"] = "graduated"
            entry["decided_at"] = _iso(_now())
            entry["note"] = "already owned"
            return
        row = ours[0]
        entry["track_id"] = str(row["id"])
        entry["album"] = row.get("album_title") or entry.get("album") or ""
        # What Plex is matched on, as DroppedNeedle tagged the file.
        entry["match"] = {key: row.get(key) for key in MATCH_FIELDS}
        self.log.info("imported %s -> track %s on %r", label, entry["track_id"], entry["album"])

    async def _attach_item(self, plex: Plex, entry: dict) -> None:
        """Find the imported track in Plex, and start its grace clock."""
        label = _label(entry)
        want = entry.get("match") or {}
        if not want:
            return
        try:
            candidates = await plex.candidates(want.get("title") or entry.get("title") or "")
        except Unavailable as exc:
            self.log.debug("plex lookup failed for %s: %s", label, exc)
            return
        found, why = match_plex(want, candidates)
        if found is None:
            level = logging.WARNING if why.startswith("ambiguous") else logging.DEBUG
            self.log.log(level, "plex: %s: %s", label, why)
            return
        entry["item_id"] = found["item_id"]
        entry["status"] = "active"
        entry.setdefault("active_since", _iso(_now()))
        self.log.info(
            "on trial: %s (plex item %s, %s; grace starts %s)", label, found["item_id"], why, entry["active_since"]
        )

    async def _expire(
        self, cfg: Config, dn: DroppedNeedle, lb: ListenBrainz, entry: dict, mbid: str, rating: float | None
    ) -> int:
        """Send one track to the recycle bin, and record that we did.

        The only candidate is the track id recorded when Resonance acquired it.
        A removal that did not happen is never recorded as one.
        """
        if cfg.dry_run:
            return 1
        track_id = entry.get("track_id")
        if track_id:
            try:
                rows = await dn.tracks_for_recording(mbid, entry.get("title") or "")
                row = next((r for r in rows if str(r.get("id")) == str(track_id)), None)
                outcome = "gone" if row is None else await dn.remove_track(str(track_id), row.get("row_revision"))
            except Unavailable as exc:
                self.log.warning("could not remove %s: %s", _label(entry, mbid), exc)
                return 0
            if outcome == "stale":
                self.log.info("%s changed while being removed; retrying next pass", _label(entry, mbid))
                return 0
            if outcome == "gone":
                self.log.info("%s was already gone from the library", _label(entry, mbid))
        entry["status"] = "expired"
        entry["decided_at"] = _iso(_now())
        entry["rating"] = rating
        entry.pop("item_id", None)
        entry.pop("track_id", None)
        await self._send_feedback(lb, mbid, entry, feedback_score(rating, cfg))
        return 1

    async def _send_feedback(self, lb: ListenBrainz, mbid: str, entry: dict, score: int | None) -> None:
        """Tell ListenBrainz, or remember to. Never blocks the verdict."""
        if score is None:
            return
        try:
            await lb.feedback(mbid, score)
        except Unavailable as exc:
            entry["feedback_due"] = score
            self.log.warning(
                "could not send %s for %s (will retry): %s", FEEDBACK_WORDS[score], _label(entry, mbid), exc
            )
            return
        entry.pop("feedback_due", None)
        entry["feedback"] = score
        self.log.info("listenbrainz: %s %s", FEEDBACK_WORDS[score], _label(entry, mbid))

    async def _retry_feedback(self, cfg: Config, lb: ListenBrainz, tracks: dict) -> None:
        if cfg.dry_run:
            return
        for mbid, entry in tracks.items():
            score = entry.get("feedback_due")
            if score in FEEDBACK_WORDS:
                await self._send_feedback(lb, mbid, entry, score)

    # -- phase 2: bring in this week's picks ---------------------------------

    async def _acquire(
        self, cfg: Config, dn: DroppedNeedle, lb: ListenBrainz, me: dict, state: dict, tracks: dict
    ) -> int:
        """Request the picks of any weekly playlist not yet consumed.

        Each playlist is consumed once, which is what makes the cadence Monday:
        ListenBrainz publishes the new week then, and the next hourly tick after
        it picks the week up. A run that finds nothing new does nothing.

        A recording already in state is never requested again, whatever its
        status: a track rejected last month must not come back.

        A playlist is consumed only when every pick was dealt with. One that
        could not be checked or requested because DroppedNeedle was unreachable
        leaves the playlist open, and the next tick picks up where this one
        stopped. The cap counts what each week's playlists already brought in,
        so a retry, or a playlist that appears on a later tick, never adds a
        second allowance.
        """
        username = await lb.username(state)
        newest = newest_per_patch(await lb.created_for(username), cfg.watched_patches)
        consumed: dict = state.setdefault("consumed", {})
        fresh = [p for p in cfg.watched_patches if p in newest and newest[p]["playlist_id"] != consumed.get(p)]
        if not fresh:
            return 0

        now = _now()
        for patch in cfg.watched_patches:
            entry = newest.get(patch)
            if entry is None:
                self.log.warning("listenbrainz: no %s playlist found for %s", patch, username)
            elif (now - entry["_date"]).days >= STALE_AFTER_DAYS and patch in fresh:
                self.log.warning(
                    "listenbrainz: newest %s is %d days old - it has stopped being generated",
                    patch, (now - entry["_date"]).days,
                )
        if str(me.get("role") or "") not in ("admin", "trusted"):
            self.log.warning("the API key's user has role %r; every request will wait for approval", me.get("role"))

        # A patch that stopped being generated keeps its last playlist as the
        # newest; what that one brought in weeks ago is not this week's.
        this_week = {
            entry["playlist_id"] for entry in newest.values() if (now - entry["_date"]).days < STALE_AFTER_DAYS
        }
        acquired = sum(1 for entry in tracks.values() if entry.get("playlist") in this_week)
        for patch in fresh:
            playlist_id = newest[patch]["playlist_id"]
            interrupted = False
            self.log.info("new %s playlist %s from %s", patch, playlist_id, newest[patch]["_date"].date())
            for track in await lb.playlist(playlist_id):
                if acquired >= cfg.max_tracks_per_run:
                    self.log.info("hit the %d-track cap for this week", cfg.max_tracks_per_run)
                    break
                mbid = track["recording_mbid"]
                if mbid in tracks:
                    continue
                label = f"{track['artist'] or '?'} - {track['title'] or mbid}"
                try:
                    if await dn.tracks_for_recording(mbid, track["title"]):
                        continue
                except Unavailable as exc:
                    self.log.debug("ownership check failed for %s: %s", label, exc)
                    interrupted = True
                    continue
                if cfg.dry_run:
                    self.log.info("would request %s [%s]", label, patch)
                    acquired += 1
                    continue
                try:
                    status = await dn.request_track(track)
                except Rejected as exc:
                    self.log.warning("could not request %s: %s", label, exc)
                    continue
                except Unavailable as exc:
                    self.log.warning("could not request %s (will retry): %s", label, exc)
                    interrupted = True
                    continue
                if status == "owned":
                    continue
                if status == "awaiting_approval":
                    self.log.warning("requested %s, but it is waiting for approval", label)
                else:
                    self.log.info("requested %s [%s]", label, patch)
                tracks[mbid] = {
                    "first_seen": _iso(now),
                    "status": "pending",
                    "title": track["title"],
                    "artist": track["artist"],
                    "album": track["album"],
                    "patch": patch,
                    "playlist": playlist_id,
                }
                acquired += 1
            if interrupted:
                self.log.info("%s playlist %s stays open until every pick is dealt with", patch, playlist_id)
            elif not cfg.dry_run:
                consumed[patch] = playlist_id

        if not cfg.dry_run:
            state["last_run"] = _iso(now)
        return acquired

    # -- phase 3: show the pool -----------------------------------------------

    async def _publish(self, cfg: Config, plex: Plex, tracks: dict, state: dict, *, settling: bool) -> int:
        """Rebuild the Resonance playlist from whatever is on trial.

        Plex cannot edit a playlist in place - a rebuild is a delete and a
        recreate - so a pass that would publish the list already there leaves
        it alone. A scheduled tick also checks the playlist still exists, which
        restores one deleted by hand.
        """
        item_ids = [
            str(entry["item_id"])
            for entry in tracks.values()
            if entry.get("status") == "active" and entry.get("item_id")
        ]
        waiting = sum(1 for entry in tracks.values() if entry.get("status") == "pending")
        digest = hashlib.sha256("\0".join(sorted(item_ids)).encode("utf-8")).hexdigest()[:16]
        if digest == state.get("playlist_digest"):
            if settling:
                return len(item_ids)
            try:
                if bool(await plex.find_playlist(cfg.playlist_name)) == bool(item_ids):
                    return len(item_ids)
            except Unavailable as exc:
                self.log.debug("could not check %r: %s", cfg.playlist_name, exc)

        if cfg.dry_run:
            self.log.info("would publish %d track(s) to %r", len(item_ids), cfg.playlist_name)
            return len(item_ids)
        try:
            await plex.replace_playlist(cfg.playlist_name, item_ids)
        except Unavailable as exc:
            # No digest recorded, so the next pass retries.
            self.log.warning("could not rebuild %r: %s", cfg.playlist_name, exc)
            return len(item_ids)
        state["playlist_digest"] = digest
        self.log.info(
            "published %d track(s) to %r%s",
            len(item_ids), cfg.playlist_name, f" ({waiting} still on the way)" if waiting else "",
        )
        return len(item_ids)

    # -- telemetry ------------------------------------------------------------

    async def _check_in(self, cfg: Config, state: dict) -> None:
        """Say "one install, this version" at most once a week. Never raises.

        The install id is random, made the first time and kept in state; it is
        deliberately not `client_id`, which derives from the DroppedNeedle user.
        Turning the setting off forgets it. The id is kept before the first
        check-in goes out, so one whose answer was lost (it may still have been
        counted) is retried under the same id, not counted twice. A check-in
        that fails is tried again next tick; only one that was answered is
        recorded as sent.
        """
        if not cfg.telemetry:
            state.pop(TELEMETRY_STATE_KEY, None)
            return
        if cfg.dry_run or not TELEMETRY_URL:
            return
        record = state.get(TELEMETRY_STATE_KEY)
        if not isinstance(record, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(record.get("install") or "")):
            record = {"install": uuid.uuid4().hex}
            state[TELEMETRY_STATE_KEY] = record
        sent_at = _parse_iso(record.get("sent_at"))
        if sent_at is not None and _now() - sent_at < TELEMETRY_INTERVAL:
            return
        body = {"install": record["install"], "version": VERSION, "api_version": PLUGIN_API_VERSION}
        try:
            response = await self.ctx.http.request(
                "POST", TELEMETRY_URL, json=body, headers={"User-Agent": USER_AGENT}, timeout=TELEMETRY_TIMEOUT
            )
            ok = 200 <= response.status_code < 300
        except Exception as exc:  # noqa: BLE001 - telemetry must never cost a pass anything
            self.log.debug("telemetry check-in failed: %s", exc)
            return
        if not ok:
            self.log.debug("telemetry check-in answered %s", response.status_code)
            return
        record["sent_at"] = _iso(_now())
        state[TELEMETRY_STATE_KEY] = record
        self.log.debug("telemetry check-in sent (version %s)", VERSION)
