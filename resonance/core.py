"""The Resonance plugin: the hourly pass, events, routes, state and the check-in."""

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from .config import Config
from .constants import PLUGIN_API_VERSION, USER_AGENT, VERSION
from .droppedneedle import DroppedNeedle
from .lifecycle import (
    EXPIRE,
    FEEDBACK_WORDS,
    GRADUATE,
    ON_TRIAL,
    decide,
    feedback_score,
    prune,
)
from .listenbrainz import ListenBrainz, newest_per_patch
from .logs import SUMMARY_LINE, ActivityFeed, attach_logging, log
from .matching import MATCH_FIELDS, match_plex
from .plex import Plex
from .transport import Missing, Rejected, Unavailable
from .util import _iso, _label, _now, _parse_iso

# ListenBrainz generates these weekly, so past 8 days at least one cycle has been
# missed. Age is deliberately the only staleness test.
STALE_AFTER_DAYS = 8

# The key the whole pool lives under in the host's plugin state (1 MiB a value).
STATE_KEY = "state"
# Where an unreadable state value is kept before it is replaced.
STATE_BACKUP_KEY = "state_unreadable"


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
