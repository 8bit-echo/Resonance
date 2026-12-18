"""The plugin's logger, its log file, and the activity feed on the plugin page."""

import collections
import logging
import logging.handlers
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .util import _iso, _parse_iso

log = logging.getLogger("plugin.resonance")


# ---------------------------------------------------------------------------
# The log file.
#
# Every interesting decision this plugin makes is a deletion, so a run that goes
# wrong invisibly is the one failure it cannot afford. The host keeps the
# plugin's stderr in the server log; Resonance also tees every record, debug
# included, into a file in the plugin's data folder, which the plugins volume
# makes readable from the host:
#
#     tail -f plugins/.data/resonance/logs/resonance.log
#
# The data folder, not the code folder: an install, update or Remove replaces
# the code folder, and the log has to outlive those. If the data folder is not
# writable it falls back to the code folder. Nothing here is allowed to be
# fatal: no file means no file log, not no plugin.
# ---------------------------------------------------------------------------

LOG_DIR = "logs"
LOG_FILE = "resonance.log"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUPS = 3

# Marks our handlers so a rebuilt instance replaces them instead of stacking.
LOG_HANDLER_TAG = "_resonance_log"


def attach_logging(logger: logging.Logger, folders: list[Path]) -> Path | None:
    """Give `logger` its own stderr handler (INFO) and file handler (DEBUG).

    Propagation is switched off because the host's root handler would otherwise
    copy every debug line into the server log. Returns the file's path, or None
    when no folder could take it.
    """
    for existing in list(logger.handlers):
        if getattr(existing, LOG_HANDLER_TAG, False):
            logger.removeHandler(existing)
            existing.close()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    stderr = logging.StreamHandler(sys.stderr)
    stderr.setLevel(logging.INFO)
    stderr.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    setattr(stderr, LOG_HANDLER_TAG, True)
    logger.addHandler(stderr)

    formatter = logging.Formatter("%(asctime)s.%(msecs)03dZ %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    # UTC, matching the timestamps in the state.
    formatter.converter = time.gmtime
    for folder in folders:
        path = folder / LOG_DIR / LOG_FILE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(
                path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
            )
        except OSError as exc:
            logger.debug("no file log at %s (%s)", path, exc)
            continue
        handler.setFormatter(formatter)
        handler.setLevel(logging.DEBUG)
        setattr(handler, LOG_HANDLER_TAG, True)
        logger.addHandler(handler)
        return path
    return None


# How many recent lines the panel on the plugin page can show.
ACTIVITY_LINES = 60


class ActivityFeed(logging.Handler):
    """Keeps the last INFO-and-above lines in memory for the plugin page."""

    def __init__(self, size: int = ACTIVITY_LINES) -> None:
        super().__init__(logging.INFO)
        self.lines: collections.deque = collections.deque(maxlen=size)
        setattr(self, LOG_HANDLER_TAG, True)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string is not worth a crash
            message = str(record.msg)
        when = datetime.fromtimestamp(record.created, timezone.utc).isoformat()
        self.lines.append({"at": when, "level": record.levelname.lower(), "text": message})

    def seed(self, path: Path | None) -> None:
        """Carry the last lines over from the file log, so a relaunch (a
        toggle, an update, a server restart) does not blank the plugin page."""
        if path is None:
            return
        try:
            with path.open("rb") as handle:
                handle.seek(0, 2)
                handle.seek(max(0, handle.tell() - 64 * 1024))
                tail = handle.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return
        kept = []
        for line in tail:
            found = LOG_LINE.match(line)
            if found and found["level"] != "DEBUG":
                when = _parse_iso(found["at"].replace(" ", "T"))
                kept.append({"at": _iso(when) if when else found["at"], "level": found["level"].lower(), "text": found["text"]})
        self.lines.extend(kept[-(self.lines.maxlen or ACTIVITY_LINES):])


# A file-log line, as attach_logging's formatter writes it.
LOG_LINE = re.compile(r"^(?P<at>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+Z) (?P<level>[A-Z]+) +(?P<text>.*)$")
# The closing line of a pass, in the file log.
SUMMARY_LINE = re.compile(r"^(?P<summary>\d+ on trial, .*?)(?: \([\d.]+s\))?$")
