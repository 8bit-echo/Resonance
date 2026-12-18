"""Matching a DroppedNeedle library row to the one Plex item that is the same file."""

import re
import unicodedata
from typing import Any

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
