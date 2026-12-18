"""The state's statuses, and the decisions that move a track through them."""

from datetime import datetime, timedelta

from .config import Config
from .util import _now, _parse_iso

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
