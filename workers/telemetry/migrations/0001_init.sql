-- One row per install: what it runs now, and when it was first and last heard from.
CREATE TABLE IF NOT EXISTS installs (
  install     TEXT PRIMARY KEY,
  version     TEXT NOT NULL,
  api_version INTEGER NOT NULL,
  first_seen  TEXT NOT NULL,
  last_seen   TEXT NOT NULL
);

-- One row per install per week (keyed by the week's Monday, UTC). The history:
-- `installs` only holds the latest of each, so trends are read from here.
CREATE TABLE IF NOT EXISTS checkins (
  week    TEXT NOT NULL,
  install TEXT NOT NULL,
  version TEXT NOT NULL,
  PRIMARY KEY (week, install)
);
