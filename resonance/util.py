"""Small helpers every part of the plugin uses: timestamps and track labels."""

from datetime import datetime, timezone
from typing import Any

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


def _label(entry: dict, mbid: str = "") -> str:
    return f"{entry.get('artist') or '?'} - {entry.get('title') or mbid or '?'}"
