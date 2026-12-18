"""Plex's HTTP API: ratings and playlists."""

from .config import Config
from .constants import VERSION
from .logs import log
from .matching import norm_text, plex_candidate, plex_rating
from .transport import Missing, Unavailable, _json, _request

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
