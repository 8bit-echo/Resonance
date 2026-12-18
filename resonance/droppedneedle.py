"""DroppedNeedle's REST API, under an admin API key."""

from typing import Any

from .config import Config
from .transport import Rejected, Unavailable, _json, _request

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
