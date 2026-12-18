"""Resonance: an ephemeral weekly discovery pool for DroppedNeedle v3.

DroppedNeedle already generates weekly recommendations. What it has no notion of
is a track that is *on trial*: downloaded so you can hear it, kept only if you
say so, and otherwise removed. Resonance adds that lifecycle.

Each week (ListenBrainz regenerates its weekly playlists on Monday):

  ListenBrainz weekly-exploration / weekly-jams
    -> recordings you do not already own
    -> DroppedNeedle acquires them, one track at a time
    -> the "Resonance" playlist in Plex
    -> you rate what you hear, in Plexamp
    -> 3+ stars: graduate. It stays, and joins "Resonated".
                 4-5 stars also sends ListenBrainz a love.
       1-2 stars: removed today, and ListenBrainz gets a hate.
       unrated:   removed once the grace period (14 days) lapses.

Four surfaces are in play, because no single one is enough:

  * the plugin protocol gives the hourly beat, the settings, a little state,
    and the import_finished event;
  * DroppedNeedle's own REST API, under an admin API key, requests tracks,
    finds them in the library and moves them to the recycle bin;
  * Plex's HTTP API holds the ratings and the playlists - DroppedNeedle cannot
    write a Plex playlist, and ratings given in Plexamp never reach it;
  * ListenBrainz's API supplies the weekly picks and takes the feedback.

DroppedNeedle runs a plugin as its own process and offers no way into the
server's code. Everything Resonance needs from the host - who it acts for,
the Plex and ListenBrainz credentials, the library catalogue - arrives as
settings (the secret ones encrypted by the host) or over the REST API.

"Ephemeral" is a lifecycle, not a directory. DroppedNeedle places every import
into its first library root, so isolation is by provenance instead: Resonance
only ever removes a track it recorded itself, acquired for this pool. Nothing it
did not put there is a candidate for removal, ever.
"""

# The package, one module per concern:
#
#   core.py           Resonance itself: the pass, events, routes, state, check-in
#   lifecycle.py      statuses and the decisions (decide, feedback_score, prune)
#   droppedneedle.py  DroppedNeedle's REST API
#   plex.py           Plex's HTTP API
#   matching.py       matching a library row to its Plex item
#   listenbrainz.py   ListenBrainz's API and playlist parsing
#   config.py         settings and their parsing
#   transport.py      the one HTTP call, and Unavailable and friends
#   logs.py           the logger, the file log and the activity feed
#   util.py           timestamps and labels
#   constants.py      VERSION (bumped by release-please), API version, User-Agent

from .config import DEFAULTS, Config
from .core import Resonance
from .constants import PLUGIN_API_VERSION, VERSION

__all__ = ["DEFAULTS", "PLUGIN_API_VERSION", "VERSION", "Config", "Resonance"]
