"""Settings: defaults, tolerant parsing, and the parsed Config."""

from typing import Any

from .logs import log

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


TRUTHY = {"1", "true", "yes", "on", "y"}
FALSY = {"0", "false", "no", "off", "n"}
# What turns the graduated playlist off. A blank value means the default, the
# same as for every other setting, so turning it off takes a word.
DISABLED = {"off", "none"}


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
