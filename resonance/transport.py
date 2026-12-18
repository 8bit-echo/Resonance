"""The one HTTP call every remote client goes through, and the failures it raises."""

from typing import Any
from urllib.parse import urlsplit

# How long any one call to DroppedNeedle, Plex or ListenBrainz may take.
HTTP_TIMEOUT = 30.0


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
