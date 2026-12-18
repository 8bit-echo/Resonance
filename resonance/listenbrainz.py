"""ListenBrainz: the weekly picks, and the love/hate feedback."""

import asyncio
import hashlib
from typing import Any

from .config import Config
from .constants import USER_AGENT
from .transport import Unavailable, _json, _request
from .util import _parse_iso

LISTENBRAINZ_API = "https://api.listenbrainz.org/1"


# The longest a rate-limited ListenBrainz call waits before its one retry.
RATE_LIMIT_WAIT_MAX = 15.0

# Where troi records which patch generated a playlist, inside the JSPF extension.
JSPF_EXTENSION = "https://musicbrainz.org/doc/jspf#playlist"
RECORDING_PREFIX = "https://musicbrainz.org/recording/"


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
