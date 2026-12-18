"""Tests for Resonance that need no DroppedNeedle, Plex or ListenBrainz.

The plugin imports only the standard library, so it loads directly. The pure
parts are tested as functions; the run is tested end to end against fakes of
the three HTTP APIs and of the ctx the host's Python helper builds.

Run:  python3 tests/test_pure.py
"""

import asyncio
import importlib.util
import json
import sys
import tempfile
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("resonance_plugin", ROOT / "plugin.py")
R = importlib.util.module_from_spec(spec)
sys.modules["resonance_plugin"] = R
spec.loader.exec_module(R)
# plugin.py has put the package on sys.path. The pure parts are tested in the
# modules that hold them; R is the entrypoint, as the host sees it.
from resonance import core, lifecycle, listenbrainz, matching, util  # noqa: E402

FAILURES = []


def check(label, got, want):
    if got != want:
        FAILURES.append(f"{label}: got {got!r}, want {want!r}")


def section(name):
    print(f"\n{name}")


NOW = datetime.now(timezone.utc)

# -- the manifest ---------------------------------------------------------------
# DroppedNeedle v3.4.0 refuses unknown keys, and refused the whole plugin over
# one `description` on a route. These are the fields its parser accepts.

section("manifest")

ACCEPTED = {
    None: {"plugin", "schedule", "settings", "capability", "route", "plugin_ui"},
    "plugin": {"name", "display_name", "version", "api_version", "entrypoint", "command",
               "capabilities", "description", "author", "homepage"},
    "schedule": {"interval_minutes", "run_on_load"},
    "settings": {"key", "label", "help", "secret"},
    "route": {"path", "method", "auth", "rate_limit_per_minute"},
    "plugin_ui": {"entry", "pages", "external_url"},
}
manifest = tomllib.loads((ROOT / "plugin.toml").read_text())
check("top-level keys", set(manifest) - ACCEPTED[None], set())
check("plugin keys", set(manifest["plugin"]) - ACCEPTED["plugin"], set())
check("schedule keys", set(manifest["schedule"]) - ACCEPTED["schedule"], set())
for table in ("settings", "route"):
    for row in manifest[table]:
        check(f"{table} keys", set(row) - ACCEPTED[table], set())
check("plugin_ui keys", set(manifest["plugin_ui"]) - ACCEPTED["plugin_ui"], set())
check("panel script exists", (ROOT / manifest["plugin_ui"]["entry"]).is_file(), True)
check("panel reads the search route", any(r["path"] == "search" and r["method"] == "GET" for r in manifest["route"]), True)
check("api_version", (manifest["plugin"]["api_version"], R.PLUGIN_API_VERSION), (2, 2))
check("settings match DEFAULTS", {s["key"] for s in manifest["settings"]}, set(R.DEFAULTS))
check("credentials are secret", {s["key"] for s in manifest["settings"] if s.get("secret")},
      {k for k in R.DEFAULTS if k.endswith(("_token", "_api_key"))})
readme = (ROOT / "README.md").read_text()
check("README documents every setting", [k for k in R.DEFAULTS if f"`{k}`" not in readme], [])

# release-please bumps each of these; they only ever move together.
versions = {
    "plugin.toml": manifest["plugin"]["version"],
    "resonance/constants.py": R.VERSION,
    "version.txt": (ROOT / "version.txt").read_text().strip(),
    ".release-please-manifest.json": json.loads((ROOT / ".release-please-manifest.json").read_text())["."],
}
check("one version everywhere", set(versions.values()), {manifest["plugin"]["version"]})

# -- settings -----------------------------------------------------------------

section("settings")

check("grace default is 14", R.Config({}).unrated_grace_days, 14)
check("playlist default", R.Config({}).playlist_name, "Resonance")
check("graduated default", R.Config({}).graduated_playlist_name, "Resonated")
check("graduated blank is the default", R.Config({"graduated_playlist_name": " "}).graduated_playlist_name, "Resonated")
check("graduated off disables", R.Config({"graduated_playlist_name": "Off"}).graduated_playlist_name, "")
check("graduated none disables", R.Config({"graduated_playlist_name": "none"}).graduated_playlist_name, "")
check("plain value", R.Config({"graduate_rating_min": "8"}).graduate_rating_min, 8)
check("float string", R.Config({"graduate_rating_min": "7.9"}).graduate_rating_min, 7)
check("garbage falls back", R.Config({"graduate_rating_min": "seven"}).graduate_rating_min, 6)
check("clamped high", R.Config({"graduate_rating_min": "9999"}).graduate_rating_min, 10)
check("clamped low", R.Config({"unrated_grace_days": "-5"}).unrated_grace_days, 1)
check("infinity falls back", R.Config({"unrated_grace_days": "inf"}).unrated_grace_days, 14)
check("love never below keep", R.Config({"graduate_rating_min": "8", "love_rating_min": "6"}).love_rating_min, 8)
check("hate always below keep", R.Config({"graduate_rating_min": "4", "hate_rating_max": "6"}).hate_rating_max, 3)
check("bool", R.Config({"dry_run": "TRUE"}).dry_run, True)
check("bool nonsense is false", R.Config({"dry_run": "maybe"}).dry_run, False)
check("telemetry is on by default", R.Config({}).telemetry, True)
check("telemetry false turns it off", R.Config({"telemetry": "False"}).telemetry, False)
check("telemetry off turns it off", R.Config({"telemetry": "off"}).telemetry, False)
check("telemetry nonsense leaves it on", R.Config({"telemetry": "maybe"}).telemetry, True)
check("patch list", R.Config({"watched_patches": "a, b ,,c"}).watched_patches, ("a", "b", "c"))
check("url trailing slash", R.Config({"plex_url": "http://p:32400/"}).plex_url, "http://p:32400")
check("dn url default", R.Config({}).droppedneedle_url, "http://127.0.0.1:8688")
check(
    "missing lists the required settings",
    R.Config({}).missing(),
    ["droppedneedle_api_key", "plex_url", "plex_token", "listenbrainz_token"],
)


class Hostile:
    def get(self, key):
        raise RuntimeError("settings mapping exploded")


check("broken mapping still yields defaults", R.Config(Hostile()).unrated_grace_days, 14)


class Recording(dict):
    def get(self, key, default=None):
        self.asked = getattr(self, "asked", set()) | {key}
        return super().get(key, default)


seen = Recording()
R.Config(seen)
check("Config reads every setting", set(R.DEFAULTS) - seen.asked, set())

# -- ListenBrainz shapes --------------------------------------------------------

section("listenbrainz")


def lb_listing(*entries):
    return {
        "playlists": [
            {
                "playlist": {
                    "identifier": f"https://listenbrainz.org/playlist/{pid}",
                    "date": date,
                    "extension": {
                        listenbrainz.JSPF_EXTENSION: {"additional_metadata": {"algorithm_metadata": {"source_patch": patch}}}
                    },
                }
            }
            for pid, date, patch in entries
        ]
    }


listing = listenbrainz.summarize_playlists(
    lb_listing(
        ("old", (NOW - timedelta(days=7)).isoformat(), "weekly-jams"),
        ("new", NOW.isoformat(), "weekly-jams"),
        ("exp", NOW.isoformat(), "weekly-exploration"),
        ("daily", NOW.isoformat(), "daily-jams"),
    )
)
check("summarize ids", [p["playlist_id"] for p in listing], ["old", "new", "exp", "daily"])
newest = listenbrainz.newest_per_patch(listing, ("weekly-exploration", "weekly-jams"))
check("newest per patch", {k: v["playlist_id"] for k, v in newest.items()}, {"weekly-jams": "new", "weekly-exploration": "exp"})
check("garbage listing", listenbrainz.summarize_playlists({"playlists": [None, {}]}), [])


def lb_track(mbid, title, artist="Artist", album="Album", duration=200_000):
    return {
        "identifier": [f"https://musicbrainz.org/recording/{mbid}"],
        "title": title,
        "creator": artist,
        "album": album,
        "duration": duration,
        "extension": {
            "https://musicbrainz.org/doc/jspf#track": {
                "additional_metadata": {"artists": [{"artist_mbid": "art-1"}]}
            }
        },
    }


tracks = listenbrainz.playlist_tracks({"playlist": {"track": [lb_track("m1", "Song"), {"identifier": "nope", "title": "x"}]}})
check("playlist tracks keep recordings only", [t["recording_mbid"] for t in tracks], ["m1"])
check("duration to seconds", tracks[0]["duration_seconds"], 200)
check("artist mbid", tracks[0]["artist_mbid"], "art-1")

# -- the decision -------------------------------------------------------------

section("decide")

cfg = R.Config({})
fresh = NOW - timedelta(days=1)
old = NOW - timedelta(days=15)
check("3 stars graduates", lifecycle.decide(6.0, fresh, cfg, NOW), lifecycle.GRADUATE)
check("5 stars graduates", lifecycle.decide(10.0, fresh, cfg, NOW), lifecycle.GRADUATE)
check("2 stars expires at once", lifecycle.decide(4.0, fresh, cfg, NOW), lifecycle.EXPIRE)
check("half star expires at once", lifecycle.decide(1.0, fresh, cfg, NOW), lifecycle.EXPIRE)
check("unrated waits", lifecycle.decide(None, fresh, cfg, NOW), lifecycle.KEEP)
check("cleared rating waits", lifecycle.decide(0.0, fresh, cfg, NOW), lifecycle.KEEP)
check("unrated expires after 14d", lifecycle.decide(None, old, cfg, NOW), lifecycle.EXPIRE)
check("13 days still waits", lifecycle.decide(None, NOW - timedelta(days=13), cfg, NOW), lifecycle.KEEP)
check("unknown start never expires", lifecycle.decide(None, None, cfg, NOW), lifecycle.KEEP)

section("feedback_score")

check("5 stars love", lifecycle.feedback_score(10.0, cfg), 1)
check("4 stars love", lifecycle.feedback_score(8.0, cfg), 1)
check("3.5 stars nothing", lifecycle.feedback_score(7.0, cfg), None)
check("3 stars nothing", lifecycle.feedback_score(6.0, cfg), None)
check("2.5 stars nothing", lifecycle.feedback_score(5.0, cfg), None)
check("2 stars hate", lifecycle.feedback_score(4.0, cfg), -1)
check("1 star hate", lifecycle.feedback_score(2.0, cfg), -1)
check("cleared is not a hate", lifecycle.feedback_score(0.0, cfg), None)
check("unrated nothing", lifecycle.feedback_score(None, cfg), None)

# -- state --------------------------------------------------------------------

section("prune")

pool = {
    "a": {"status": "expired", "decided_at": (NOW - timedelta(days=200)).isoformat()},
    "b": {"status": "graduated", "decided_at": (NOW - timedelta(days=10)).isoformat()},
    "c": {"status": "pending"},
}
check("prune drops old tombstones", lifecycle.prune(pool), 1)
check("prune keeps the rest", sorted(pool), ["b", "c"])

# -- Plex matching ------------------------------------------------------------

section("norm_text")

check("feat stripped", matching.norm_text("Shivering (feat. Spiritbox)", strip_feat=True), "shivering")
check("ft stripped", matching.norm_text("Song ft. X", strip_feat=True), "song")
check("accents", matching.norm_text("Beyoncé"), "beyonce")
check("ampersand", matching.norm_text("Simon & Garfunkel"), "simon and garfunkel")
check("feat kept when not asked", matching.norm_text("A feat B"), "a feat b")

section("match_plex")


def cand(item, title="Song", album="Album", artist="Artist", index=1, disc=1, duration=200.0):
    return {
        "item_id": item, "title": title, "album": album, "artists": [artist],
        "index": index, "disc": disc, "duration_seconds": duration, "rating": None,
    }


want = {
    "title": "Song", "album_title": "Album", "artist_name": "Artist",
    "track_number": 1, "disc_number": 1, "duration_seconds": 200.4,
}
found, why = matching.match_plex(want, [cand("1"), cand("2", album="Live")])
check("strict match", found and found["item_id"], "1")
found, why = matching.match_plex(want, [cand("1"), cand("2")])
check("two identical is ambiguous", found, None)
check("ambiguous says so", why.startswith("ambiguous"), True)
found, _ = matching.match_plex(want, [cand("1", album="Album (Deluxe)")])
check("loose match on artist and duration", found and found["item_id"], "1")
found, _ = matching.match_plex(want, [cand("1", album="Album (Deluxe)", duration=260.0)])
check("loose needs the duration", found, None)
found, _ = matching.match_plex(want, [cand("1", album="Album (Deluxe)", artist="Someone Else")])
check("loose needs the artist", found, None)
found, _ = matching.match_plex(want, [cand("1", album="Album (Deluxe)", artist="Artist and Friends")])
check("loose accepts a fuller credit", found and found["item_id"], "1")
found, _ = matching.match_plex(want, [cand("1", album="Album (Deluxe)", artist="Artistry")])
check("loose needs whole words of the artist", found, None)
found, _ = matching.match_plex({**want, "duration_seconds": None}, [cand("1", album="Other")])
check("loose without a duration refuses", found, None)
found, _ = matching.match_plex(want, [cand("1", index=2)])
check("wrong track number falls to loose", found and found["item_id"], "1")
found, _ = matching.match_plex(want, [cand("1", index=2), cand("2", index=1, album="Other")])
check("loose ambiguity refuses", found, None)
found, _ = matching.match_plex({**want, "title": "Song (feat. X)"}, [cand("1")])
check("feat in DN title still matches", found and found["item_id"], "1")
found, _ = matching.match_plex(want, [cand("1", title="Song (Live)")])
check("different title no match", found, None)
check("plex candidate maps fields", matching.plex_candidate(
    {"ratingKey": 5, "title": "T", "parentTitle": "A", "grandparentTitle": "G", "originalTitle": "O",
     "index": 3, "parentIndex": 1, "duration": 1500, "userRating": 8}
), {"item_id": "5", "title": "T", "album": "A", "artists": ["O", "G"], "index": 3, "disc": 1,
    "duration_seconds": 1.5, "rating": 8.0})

# -- the run, against fakes ---------------------------------------------------

section("run")


class Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self.headers = {}
        self.content = b"" if body is None else json.dumps(body).encode()

    def json(self):
        return json.loads(self.content or b"null")


class World:
    """DroppedNeedle, Plex and ListenBrainz, as far as Resonance can see them."""

    def __init__(self):
        self.library = []          # DroppedNeedle rows
        self.plex = {}             # item id -> metadata
        self.playlists = {}        # plex playlist id -> {"title", "items"}
        self.lb_playlists = {}     # id -> (date, patch, tracks)
        self.feedback = []
        self.requests = []
        self.removed = []
        self.calls = []
        self.user_agents = set()
        self.next_id = 100
        self.lb_throttle = 0       # answer this many ListenBrainz calls with 429
        self.lb_down = False
        self.plex_down = False
        self.plex_playlists_down = False
        self.garbage = set()       # hosts that answer 200 with a body that isn't JSON
        self.request_answers = {}  # recording mbid -> HTTP status for its request
        self.pings = []            # (body, User-Agent) of each telemetry check-in
        self.telemetry_answer = 204  # an int status, or an exception to raise

    def add_library(self, mbid, title, *, added=None, album="Album", index=1, duration=200.0):
        row = {
            "id": f"t-{mbid}", "title": title, "recording_mbid": mbid, "album_title": album,
            "artist_name": "Artist", "track_number": index, "disc_number": 1,
            "duration_seconds": duration, "date_added": (added or datetime.now(timezone.utc)).timestamp(),
            "row_revision": 1,
        }
        self.library.append(row)
        return row

    def add_plex(self, item, title, *, album="Album", index=1, rating=None):
        self.plex[item] = {
            "ratingKey": item, "title": title, "parentTitle": album, "grandparentTitle": "Artist",
            "index": index, "parentIndex": 1, "duration": 200_000, "userRating": rating,
        }

    async def request(self, method, url, *, params=None, headers=None, json=None, **_):  # noqa: A002
        parts = urlsplit(url)
        query = {**{k: v[0] for k, v in parse_qs(parts.query).items()}, **(params or {})}
        self.calls.append((method, parts.netloc, parts.path))
        if parts.netloc in self.garbage:
            response = Response(200)
            response.content = b"<html>Bad gateway</html>"
            return response
        if parts.netloc == "dn":
            return self._dn(method, parts.path, query, json, headers or {})
        if parts.netloc == "plex":
            return self._plex(method, parts.path, query)
        if parts.netloc == "telemetry":
            if isinstance(self.telemetry_answer, Exception):
                raise self.telemetry_answer
            self.pings.append((json, (headers or {}).get("User-Agent")))
            return Response(self.telemetry_answer)
        self.user_agents.add((headers or {}).get("User-Agent", "DroppedNeedle-Plugin/resonance"))
        return self._lb(method, parts.path, json)

    async def get(self, url, **kw):
        return await self.request("GET", url, **kw)

    async def post(self, url, **kw):
        return await self.request("POST", url, **kw)

    def _dn(self, method, path, query, body, headers):
        if headers.get("X-Api-Key") != "key":
            return Response(401, {"error": {"code": "UNAUTHORIZED"}})
        if path == "/api/v3/me":
            return Response(200, {"id": "u1", "role": "admin"})
        if path == "/api/v3/library/tracks" and method == "GET":
            q = query.get("q", "").casefold()
            return Response(200, {"items": [r for r in self.library if q in r["title"].casefold()]})
        if path == "/api/v3/requests/tracks" and body["recording_mbid"] in self.request_answers:
            return Response(self.request_answers[body["recording_mbid"]], {"error": {"code": "REFUSED"}})
        if path == "/api/v3/requests/tracks":
            if any(r["recording_mbid"] == body["recording_mbid"] for r in self.library):
                return Response(409, {"error": {"code": "ALREADY_IN_LIBRARY"}})
            self.requests.append(body["recording_mbid"])
            return Response(202, {"status": "queued"})
        if path.startswith("/api/v3/library/tracks/") and method == "DELETE":
            track_id = path.rsplit("/", 1)[-1]
            row = next((r for r in self.library if r["id"] == track_id), None)
            if row is None:
                return Response(404, {"error": {"code": "TRACK_NOT_FOUND"}})
            self.library.remove(row)
            self.removed.append(track_id)
            return Response(200, {"id": track_id, "removed_track_ids": [track_id]})
        return Response(404)

    def _plex(self, method, path, query):
        if self.plex_down or (self.plex_playlists_down and path.startswith("/playlists")):
            return Response(500)
        if path == "/":
            return Response(200, {"MediaContainer": {"machineIdentifier": "mach"}})
        if path == "/library/sections":
            return Response(200, {"MediaContainer": {"Directory": [{"key": "1", "type": "artist"}]}})
        if path == "/library/sections/1/search":
            q = query["query"].casefold()
            hits = [m for m in self.plex.values() if q in m["title"].casefold()]
            return Response(200, {"MediaContainer": {"Metadata": hits}})
        if path.startswith("/library/metadata/"):
            item = self.plex.get(path.rsplit("/", 1)[-1])
            return Response(200, {"MediaContainer": {"Metadata": [item]}}) if item else Response(404)
        if path == "/playlists" and method == "GET":
            return Response(200, {"MediaContainer": {"Metadata": [
                {"ratingKey": pid, "title": p["title"]} for pid, p in self.playlists.items()
            ]}})
        if path == "/playlists" and method == "POST":
            self.next_id += 1
            items = query["uri"].rsplit("/", 1)[-1].split(",")
            self.playlists[str(self.next_id)] = {"title": query["title"], "items": items}
            return Response(200, {})
        if path.startswith("/playlists/") and path.endswith("/items") and method == "PUT":
            pid = path.split("/")[2]
            self.playlists[pid]["items"] += query["uri"].rsplit("/", 1)[-1].split(",")
            return Response(200, {})
        if path.startswith("/playlists/") and method == "DELETE":
            self.playlists.pop(path.rsplit("/", 1)[-1], None)
            return Response(200)
        return Response(404)

    def _lb(self, method, path, body):
        if self.lb_down:
            return Response(503)
        if self.lb_throttle:
            self.lb_throttle -= 1
            response = Response(429)
            response.headers = {"X-RateLimit-Reset-In": "0"}
            return response
        if path == "/1/validate-token":
            return Response(200, {"valid": True, "user_name": "me"})
        if path == "/1/user/me/playlists/createdfor":
            return Response(200, lb_listing(*[(pid, d, p) for pid, (d, p, _) in self.lb_playlists.items()]))
        if path.startswith("/1/playlist/"):
            _, _, tracks = self.lb_playlists[path.rsplit("/", 1)[-1]]
            return Response(200, {"playlist": {"track": tracks}})
        if path == "/1/feedback/recording-feedback":
            self.feedback.append((body["recording_mbid"], body["score"]))
            return Response(200, {"status": "ok"})
        return Response(404)

    def plex_playlist(self, title):
        return next((p["items"] for p in self.playlists.values() if p["title"] == title), None)


class Ctx:
    def __init__(self, world, folder, **settings):
        self.settings = {
            "droppedneedle_url": "http://dn", "droppedneedle_api_key": "key",
            "plex_url": "http://plex", "plex_token": "tok", "listenbrainz_token": "lb", **settings,
        }
        self.http = world
        self.plugin_dir = folder
        self.data_dir = folder / "data"
        self.store = {}

    async def state_get(self, key):
        return self.store.get(key)

    async def state_set(self, key, value):
        self.store[key] = value

    def state(self):
        return json.loads(self.store.get("state") or "{}")


def run(coro):
    return asyncio.run(coro)


listenbrainz.LISTENBRAINZ_API = "http://lb/1"
core.TELEMETRY_URL = "http://telemetry/v1/ping"
listenbrainz.RATE_LIMIT_WAIT_MAX = 0.0

with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    world = World()
    world.lb_playlists["week1"] = (NOW.isoformat(), "weekly-exploration", [
        lb_track("new1", "Fresh"), lb_track("new2", "Other"), lb_track("own", "Owned"),
    ])
    world.add_library("own", "Owned", added=NOW - timedelta(days=300))

    # Dry run first: nothing at all may change.
    ctx = Ctx(world, folder, dry_run="true")
    run(R.Resonance(ctx).on_tick())
    check("dry run requests nothing", world.requests, [])
    check("dry run writes no state", ctx.store, {})
    check("dry run makes no playlist", world.playlists, {})

    # A real Monday.
    ctx = Ctx(world, folder)
    plugin = R.Resonance(ctx)
    run(plugin.on_tick())
    check("requests what is not owned", sorted(world.requests), ["new1", "new2"])
    state = ctx.state()
    check("week consumed", state.get("consumed"), {"weekly-exploration": "week1"})
    check("owned track untracked", "own" in state.get("tracks", {}), False)
    check("pending", {k: v["status"] for k, v in state.get("tracks", {}).items()}, {"new1": "pending", "new2": "pending"})
    check("never the DroppedNeedle User-Agent to ListenBrainz",
          [ua for ua in world.user_agents if "droppedneedle" in ua.lower()], [])

    # The same week again requests nothing new.
    world.requests.clear()
    run(plugin.on_tick())
    check("a consumed week is not re-requested", world.requests, [])

    # Both arrive; one is in Plex, one not scanned yet.
    world.add_library("new1", "Fresh")
    world.add_library("new2", "Other", index=2)
    world.add_plex("p1", "Fresh")
    run(plugin._guarded(settling=True))
    state = ctx.state()
    check("found in plex goes active", state["tracks"]["new1"]["status"], "active")
    check("not scanned stays pending", state["tracks"]["new2"]["status"], "pending")
    check("playlist published", world.plex_playlist("Resonance"), ["p1"])

    # Rate them: 4 stars, then 1 star once the second shows up.
    world.add_plex("p2", "Other", index=2)
    world.plex["p1"]["userRating"] = 8.0
    run(plugin.on_tick())
    state = ctx.state()
    check("4 stars graduates", state["tracks"]["new1"]["status"], "graduated")
    check("in Resonated", world.plex_playlist("Resonated"), ["p1"])
    check("love sent", world.feedback, [("new1", 1)])
    check("graduated track stays", any(r["recording_mbid"] == "new1" for r in world.library), True)
    check("second now on trial", world.plex_playlist("Resonance"), ["p2"])
    world.plex["p2"]["userRating"] = 2.0
    run(plugin.on_tick())
    state = ctx.state()
    check("1 star expires", state["tracks"]["new2"]["status"], "expired")
    check("recycled", world.removed, ["t-new2"])
    check("hate sent", world.feedback, [("new1", 1), ("new2", -1)])
    check("empty pool removes the playlist", world.plex_playlist("Resonance"), None)
    check("owned track never removed", any(r["recording_mbid"] == "own" for r in world.library), True)

    # A copy that predates the request is never Resonance's.
    world.lb_playlists["week2"] = ((NOW + timedelta(seconds=1)).isoformat(), "weekly-exploration", [lb_track("race", "Race")])
    run(plugin.on_tick())
    check("next week requested", "race" in world.requests, True)
    world.add_library("race", "Race", added=NOW - timedelta(days=30))
    run(plugin.on_tick())
    check("pre-existing copy is left alone", ctx.state()["tracks"]["race"]["status"], "graduated")
    check("and never removed", "t-race" in world.removed, False)

    # Unrated for 14 days.
    world.lb_playlists["week3"] = ((NOW + timedelta(seconds=2)).isoformat(), "weekly-exploration", [lb_track("slow", "Slow")])
    run(plugin.on_tick())
    world.add_library("slow", "Slow")
    world.add_plex("p3", "Slow")
    run(plugin.on_tick())
    check("slow on trial", ctx.state()["tracks"]["slow"]["status"], "active")
    stored = ctx.state()
    stored["tracks"]["slow"]["active_since"] = (NOW - timedelta(days=15)).isoformat()
    ctx.store["state"] = json.dumps(stored)
    run(plugin.on_tick())
    check("unrated after 14d expires", ctx.state()["tracks"]["slow"]["status"], "expired")
    check("no feedback for silence", [f for f in world.feedback if f[0] == "slow"], [])

    # ListenBrainz rate limits are waited out once.
    world.lb_playlists["week4"] = ((NOW + timedelta(seconds=3)).isoformat(), "weekly-exploration", [lb_track("t429", "Throttled")])
    world.lb_throttle = 1
    run(plugin.on_tick())
    check("429 retried", "t429" in world.requests, True)
    # Once by the dry run (which saves nothing), once by the real plugin, never again.
    check("username asked once per token", sum(1 for c in world.calls if c[2] == "/1/validate-token"), 2)

    # ListenBrainz down: the week waits, the playlist still follows the pool.
    world.lb_down = True
    world.add_library("t429", "Throttled")
    world.add_plex("p4", "Throttled")
    run(plugin.on_tick())
    check("lb outage still publishes", world.plex_playlist("Resonance"), ["p4"])
    world.lb_down = False

    # Not configured: says so, touches nothing.
    bare = Ctx(World(), folder, plex_token="")
    run(R.Resonance(bare).on_tick())
    check("unconfigured makes no calls", bare.http.calls, [])
    check("is_configured", R.Resonance(bare).is_configured(), False)

    # Built inside the host's loop, it starts a run of its own.
    core.STARTUP_DELAY_SECONDS = 0
    fresh_world = World()
    fresh_world.lb_playlists["w"] = (NOW.isoformat(), "weekly-exploration", [lb_track("boot", "Boot")])

    async def boot():
        started = R.Resonance(Ctx(fresh_world, folder))
        await started._startup

    run(boot())
    check("runs on its own after loading", fresh_world.requests, ["boot"])

    # Routes.
    status = run(plugin.handle_route("GET", "search", {}, None))
    check("status route", (status["status"], status["body"]["counts"].get("active")), (200, 1))
    check("unknown route", run(plugin.handle_route("GET", "nope", {}, None))["status"], 404)
    body = status["body"]
    check("status: trial list", [(t["status"], t["days_left"] is not None) for t in body["trial"]], [("active", True)])
    check("status: activity carries the summary", any("on trial," in line["text"] for line in body["activity"]), True)
    check("status: last pass", (body["last"].get("ok"), "on trial" in body["last"].get("summary", "")), (True, True))
    check("status: not running", body["running"], "")
    check("status: keep threshold for the panel", body["keep_rating"], 6)
    health = plugin.health_check()
    check("health message", (health["status"], health["message"].startswith("Last run ")), ("ok", True))

    # A restart picks the feed and the last summary back up from the file log.
    reborn = R.Resonance(Ctx(world, folder))
    check("feed seeded from the log", len(reborn.activity.lines) > 0, True)
    check("last pass seeded from the log", "on trial" in reborn.last.get("summary", ""), True)

    # A failing pass is reported as such.
    plugin.running = "running"
    check("health while running", plugin.health_check()["message"], "Running...")
    plugin.running = ""
    plugin.last = {"at": util._iso(util._now()), "ok": False, "summary": "failed: boom"}
    check("health after a failure", plugin.health_check()["status"], "error")
    check("log file written to the data folder", (folder / "data" / "logs" / "resonance.log").exists(), True)

# -- the lifecycle when something is missing -----------------------------------

section("run: outages and give-ups")


def seed(ctx, tracks, consumed=None):
    ctx.store["state"] = json.dumps({"tracks": tracks, "consumed": consumed or {}})


def ago(days):
    return (NOW - timedelta(days=days)).isoformat()


with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)

    # Plex unreachable past the grace period: the track waits, it isn't expired.
    world = World()
    world.add_library("late", "Late")
    world.add_plex("p1", "Late", rating=8.0)
    ctx = Ctx(world, folder)
    seed(ctx, {"late": {"status": "active", "first_seen": ago(20), "active_since": ago(15),
                        "track_id": "t-late", "item_id": "p1", "title": "Late", "artist": "Artist"}})
    plugin = R.Resonance(ctx)
    world.plex_down = True
    run(plugin.on_tick())
    check("unreadable rating keeps the track", ctx.state()["tracks"]["late"]["status"], "active")
    check("unreadable rating removes nothing", world.removed, [])
    world.plex_down = False
    run(plugin.on_tick())
    check("the rating counts once readable", ctx.state()["tracks"]["late"]["status"], "graduated")

    # An item Plex no longer has is matched again under its new key, keeping its clock.
    world = World()
    world.add_library("moved", "Moved")
    world.add_plex("p9", "Moved")
    ctx = Ctx(world, folder)
    since = ago(5)
    seed(ctx, {"moved": {"status": "active", "first_seen": ago(8), "active_since": since,
                         "track_id": "t-moved", "item_id": "p1", "title": "Moved", "artist": "Artist",
                         "match": {"title": "Moved", "album_title": "Album", "artist_name": "Artist",
                                   "track_number": 1, "disc_number": 1, "duration_seconds": 200.0}}})
    plugin = R.Resonance(ctx)
    run(plugin.on_tick())
    entry = ctx.state()["tracks"]["moved"]
    check("a gone item is not judged", (entry["status"], world.removed), ("active", []))
    run(plugin.on_tick())
    entry = ctx.state()["tracks"]["moved"]
    check("and is matched again", (entry["status"], entry["item_id"], entry["active_since"]), ("active", "p9", since))

    # A graduated track Plex couldn't add to the playlist is added on a later pass.
    world = World()
    world.add_library("keep", "Keep")
    world.add_plex("p5", "Keep", rating=10.0)
    ctx = Ctx(world, folder)
    seed(ctx, {"keep": {"status": "active", "first_seen": ago(3), "active_since": ago(2),
                        "track_id": "t-keep", "item_id": "p5", "title": "Keep", "artist": "Artist"}})
    plugin = R.Resonance(ctx)
    world.plex_playlists_down = True
    run(plugin.on_tick())
    check("graduates while the playlist is down", ctx.state()["tracks"]["keep"]["status"], "graduated")
    world.plex_playlists_down = False
    run(plugin.on_tick())
    check("joins the graduated playlist later", world.plex_playlist("Resonated"), ["p5"])
    check("and only once", ("playlist_due" in ctx.state()["tracks"]["keep"], world.feedback), (False, [("keep", 1)]))

    # What a pass did is saved even when a later phase fails.
    world = World()
    world.add_library("drop", "Drop")
    world.add_plex("p6", "Drop", rating=2.0)
    ctx = Ctx(world, folder)
    seed(ctx, {"drop": {"status": "active", "first_seen": ago(3), "active_since": ago(2),
                        "track_id": "t-drop", "item_id": "p6", "title": "Drop", "artist": "Artist"}})
    plugin = R.Resonance(ctx)

    async def broken_publish(*_args, **_kwargs):
        raise RuntimeError("boom")

    plugin._publish = broken_publish
    run(plugin.on_tick())
    check("a failed pass still records the removal", ctx.state()["tracks"]["drop"]["status"], "expired")

    # Unreadable state is kept aside before it is replaced.
    ctx = Ctx(World(), folder)
    ctx.store["state"] = "{not json"
    run(R.Resonance(ctx).on_tick())
    check("unreadable state is kept", ctx.store.get("state_unreadable"), "{not json")

    # An answer that isn't JSON is an outage, not an empty answer.
    world = World()
    world.add_library("odd", "Odd")
    world.add_plex("p7", "Odd")
    ctx = Ctx(world, folder)
    seed(ctx, {"odd": {"status": "active", "first_seen": ago(20), "active_since": ago(15),
                       "track_id": "t-odd", "item_id": "p7", "title": "Odd", "artist": "Artist"}})
    plugin = R.Resonance(ctx)
    world.garbage = {"plex"}
    run(plugin.on_tick())
    check("garbled Plex is not silence", (ctx.state()["tracks"]["odd"]["status"], world.removed), ("active", []))
    world.garbage = {"lb"}
    world.lb_playlists["wk"] = (NOW.isoformat(), "weekly-exploration", [lb_track("new", "New")])
    run(plugin.on_tick())
    check("garbled ListenBrainz waits for the week", (world.requests, plugin.last.get("ok")), ([], True))

    # Past twice the grace period: downloaded but never matched stays; never downloaded expires.
    world = World()
    world.add_library("lost", "Lost", added=NOW - timedelta(days=28))
    ctx = Ctx(world, folder)
    seed(ctx, {
        "lost": {"status": "pending", "first_seen": ago(29), "track_id": "t-lost", "title": "Lost", "artist": "Artist",
                 "match": {"title": "Lost", "album_title": "Album", "artist_name": "Artist"}},
        "never": {"status": "pending", "first_seen": ago(29), "title": "Never", "artist": "Artist"},
    })
    run(R.Resonance(ctx).on_tick())
    state = ctx.state()["tracks"]
    check("unmatched download is left alone",
          (state["lost"]["status"], state["lost"].get("note")), ("graduated", "never matched in Plex"))
    check("unmatched download stays in the library", (world.removed, "t-lost" in [r["id"] for r in world.library]),
          ([], True))
    check("never downloaded expires", state["never"]["status"], "expired")

    # Picks that DroppedNeedle could not take keep the playlist open; refused ones don't.
    world = World()
    world.lb_playlists["wk"] = (NOW.isoformat(), "weekly-exploration", [
        lb_track("ok", "Ok"), lb_track("flaky", "Flaky"), lb_track("bad", "Bad"),
    ])
    world.request_answers = {"flaky": 503, "bad": 422}
    ctx = Ctx(world, folder)
    plugin = R.Resonance(ctx)
    run(plugin.on_tick())
    check("the rest is requested", world.requests, ["ok"])
    check("a failed request leaves the week open", ctx.state()["consumed"], {})
    del world.request_answers["flaky"]
    run(plugin.on_tick())
    check("the retry requests what failed", world.requests, ["ok", "flaky"])
    check("then the week is consumed", ctx.state()["consumed"], {"weekly-exploration": "wk"})
    check("a refused pick is not tracked", "bad" in ctx.state()["tracks"], False)

    # The cap is the week's, not each tick's.
    world = World()
    world.lb_playlists["exp"] = (NOW.isoformat(), "weekly-exploration", [lb_track("e1", "One"), lb_track("e2", "Two")])
    ctx = Ctx(world, folder, max_tracks_per_run="1")
    plugin = R.Resonance(ctx)
    run(plugin.on_tick())
    world.lb_playlists["jams"] = (NOW.isoformat(), "weekly-jams", [lb_track("j1", "Jam")])
    run(plugin.on_tick())
    check("a late playlist shares the cap", world.requests, ["e1"])
    check("and is consumed", ctx.state()["consumed"], {"weekly-exploration": "exp", "weekly-jams": "jams"})

    # A playlist that stopped being generated doesn't use up later weeks' cap.
    world.lb_playlists["exp"] = (ago(30), "weekly-exploration", world.lb_playlists["exp"][2])
    world.lb_playlists["jams2"] = ((NOW + timedelta(seconds=1)).isoformat(), "weekly-jams", [lb_track("j2", "Jam Two")])
    run(plugin.on_tick())
    check("a stale playlist's picks don't count", world.requests, ["e1", "j2"])

# -- telemetry ----------------------------------------------------------------

section("telemetry")


def telemetry_world():
    world = World()
    world.lb_playlists["w"] = (NOW.isoformat(), "weekly-exploration", [])
    return world


with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)

    world = telemetry_world()
    run(R.Resonance(Ctx(world, folder, dry_run="true")).on_tick())
    check("a dry run sends no ping", world.pings, [])

    ctx = Ctx(world, folder)
    plugin = R.Resonance(ctx)
    run(plugin.on_tick())
    check("one ping on the first pass", len(world.pings), 1)
    body, agent = world.pings[0]
    install = ctx.state()["telemetry"]["install"]
    check("the ping carries exactly this", body, {"install": install, "version": R.VERSION, "api_version": 2})
    check("the install id is random hex", len(install) == 32 and int(install, 16) >= 0, True)
    check("never the DroppedNeedle User-Agent", "droppedneedle" in (agent or "droppedneedle").lower(), False)

    run(plugin.on_tick())
    run(plugin._guarded(settling=True))
    check("at most one ping a week", len(world.pings), 1)

    stored = ctx.state()
    stored["telemetry"]["sent_at"] = (NOW - timedelta(days=8)).isoformat()
    ctx.store["state"] = json.dumps(stored)
    run(plugin._guarded(settling=True))
    check("a settle pass never pings", len(world.pings), 1)
    run(plugin.on_tick())
    check("a week later it pings again", len(world.pings), 2)
    check("with the same install id", world.pings[1][0]["install"], install)

    # A failed ping changes nothing and is tried again next tick.
    world.telemetry_answer = 503
    stored = ctx.state()
    stored["telemetry"]["sent_at"] = (NOW - timedelta(days=8)).isoformat()
    ctx.store["state"] = json.dumps(stored)
    run(plugin.on_tick())
    check("a refused ping is not recorded", ctx.state()["telemetry"]["sent_at"], stored["telemetry"]["sent_at"])
    world.telemetry_answer = ConnectionError("no route to host")
    run(plugin.on_tick())
    check("an unreachable endpoint doesn't fail the pass", plugin.last.get("ok"), True)
    world.telemetry_answer = 204
    run(plugin.on_tick())
    check("the retry is recorded", ctx.state()["telemetry"]["sent_at"] != stored["telemetry"]["sent_at"], True)

    # Opting out sends nothing and forgets the id.
    sent = len(world.pings)
    ctx.settings["telemetry"] = "false"
    stored = ctx.state()
    stored["telemetry"]["sent_at"] = (NOW - timedelta(days=8)).isoformat()
    ctx.store["state"] = json.dumps(stored)
    run(plugin.on_tick())
    check("opted out sends nothing", len(world.pings), sent)
    check("opting out forgets the install id", "telemetry" in ctx.state(), False)

    # A first check-in whose answer is lost keeps its id for the retry.
    world = telemetry_world()
    world.telemetry_answer = TimeoutError("read timed out")
    ctx = Ctx(world, folder)
    plugin = R.Resonance(ctx)
    run(plugin.on_tick())
    kept = ctx.state().get("telemetry", {})
    check("a lost first answer keeps the id", "sent_at" not in kept and len(kept.get("install", "")) == 32, True)
    world.telemetry_answer = 204
    run(plugin.on_tick())
    check("and the retry uses it", world.pings[-1][0]["install"], kept.get("install"))

    # No endpoint configured: no ping, whatever the setting says.
    world = telemetry_world()
    core.TELEMETRY_URL = ""
    run(R.Resonance(Ctx(world, folder)).on_tick())
    check("no endpoint, no ping", world.pings, [])
    check("and the unknown host was never called", [c for c in world.calls if c[1] == "telemetry"], [])

# -- report -------------------------------------------------------------------

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for failure in FAILURES:
        print("  -", failure)
    sys.exit(1)
print("all passed")
