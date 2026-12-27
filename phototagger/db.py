"""SQLite storage. This is the only place the app keeps state."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id           INTEGER PRIMARY KEY,
    path         TEXT NOT NULL UNIQUE,   -- relative to the library
    folder       TEXT NOT NULL,
    size         INTEGER NOT NULL,
    mtime_ns     INTEGER NOT NULL,
    fingerprint  TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('existing', 'new')),
    gone         INTEGER NOT NULL DEFAULT 0,
    first_seen   TEXT NOT NULL,
    kind         TEXT NOT NULL,          -- photo or video
    taken        TEXT,                   -- YYYY-MM-DD HH:MM:SS
    lat          REAL,
    lon          REAL,
    place_trust  TEXT,                   -- recorded, unconfirmed or NULL
    camera       TEXT,
    meta_issues  TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS files_fingerprint ON files (fingerprint);
CREATE INDEX IF NOT EXISTS files_folder ON files (folder);

CREATE TABLE IF NOT EXISTS issues (
    file_id  INTEGER NOT NULL REFERENCES files (id) ON DELETE CASCADE,
    code     TEXT NOT NULL,
    detail   TEXT NOT NULL,
    PRIMARY KEY (file_id, code)
);
CREATE INDEX IF NOT EXISTS issues_code ON issues (code);

-- Changes the user has chosen but that are not in any file. NULL means no change.
CREATE TABLE IF NOT EXISTS planned (
    file_id     INTEGER PRIMARY KEY REFERENCES files (id) ON DELETE CASCADE,
    lat         REAL,
    lon         REAL,
    place_from  TEXT,                    -- a photo's path, or "the map"
    taken       TEXT,
    taken_from  TEXT,
    created     TEXT NOT NULL,
    place_source  TEXT,                  -- JSON ids of the photos the value came from
    date_source   TEXT,
    zone          TEXT,                  -- time zone of a video's planned date
    zone_from     TEXT,                  -- place, computer or you
    aside         INTEGER                -- id of the photo this is a copy of: move the file out instead of changing it
);

-- New files that are copies of another photo. Exact ones are rebuilt with the issues.
CREATE TABLE IF NOT EXISTS copies (
    file_id      INTEGER PRIMARY KEY REFERENCES files (id) ON DELETE CASCADE,
    original_id  INTEGER NOT NULL REFERENCES files (id) ON DELETE CASCADE,
    exact        INTEGER NOT NULL,
    dismissed    INTEGER NOT NULL DEFAULT 0
);
-- Which chat photos were compared, and the newest file id at that time.
CREATE TABLE IF NOT EXISTS compared (file_id INTEGER PRIMARY KEY REFERENCES files (id) ON DELETE CASCADE, mtime_ns INTEGER NOT NULL, newest INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS looks (file_id INTEGER PRIMARY KEY REFERENCES files (id) ON DELETE CASCADE, mtime_ns INTEGER NOT NULL, grey BLOB);

-- Every change written to a photo. Rows are never deleted once done.
CREATE TABLE IF NOT EXISTS batches (id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS applied (
    batch       INTEGER NOT NULL REFERENCES batches (id),
    file_id     INTEGER NOT NULL REFERENCES files (id),
    path        TEXT NOT NULL,
    original    TEXT NOT NULL,           -- untouched copy, relative to the data folder
    before_sha  TEXT NOT NULL,
    after_sha   TEXT NOT NULL,
    old         TEXT NOT NULL,
    new         TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('writing', 'done', 'undone')),
    PRIMARY KEY (batch, file_id)
);

-- Rebuilt after every scan and write.
CREATE TABLE IF NOT EXISTS suggestions (
    file_id       INTEGER PRIMARY KEY REFERENCES files (id) ON DELETE CASCADE,
    lat           REAL,
    lon           REAL,
    place_level   TEXT,                  -- strong, fair or weak
    place_reason  TEXT,
    taken         TEXT,
    date_level    TEXT,
    date_reason   TEXT,
    place_source  TEXT,                  -- JSON ids, best first
    date_source   TEXT
);

CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    _upgrade(con)
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'plans'").fetchone():  # from version 0.1
        con.executescript(
            "BEGIN; INSERT OR IGNORE INTO planned (file_id, lat, lon, place_from, taken, taken_from, created) SELECT file_id, lat, lon, source, NULL, NULL, created FROM plans; "
            "DROP TABLE plans; COMMIT;"
        )
    return con


def _upgrade(con: sqlite3.Connection) -> None:
    """Add columns that older versions didn't have."""

    def missing(table: str, column: str = "place_source") -> bool:
        return column not in {row["name"] for row in con.execute(f"PRAGMA table_info({table})")}

    def outdated() -> bool:
        return con.execute("PRAGMA user_version").fetchone()[0] < 1

    if not (outdated() or missing("planned") or missing("planned", "aside") or missing("suggestions")):
        return
    con.execute("BEGIN IMMEDIATE")  # another request may be upgrading too, so look again
    if outdated():
        # Up to version 0.8.0 existing files could be planned but never written. Drop those plans, so that
        # Apply doesn't suddenly write them. Version 0.9.0, which has this column, had already dropped them.
        if missing("files", "unlocked"):
            con.execute("DELETE FROM planned WHERE file_id IN (SELECT id FROM files WHERE status = 'existing')")
        con.execute("PRAGMA user_version = 1")
    for table in ("planned", "suggestions"):
        if missing(table):
            con.execute(f"ALTER TABLE {table} ADD COLUMN place_source TEXT")
            con.execute(f"ALTER TABLE {table} ADD COLUMN date_source TEXT")
            if table == "planned":
                con.execute(
                    "UPDATE planned SET place_source = (SELECT json_array(id) FROM files WHERE path = place_from), "
                    "date_source = (SELECT json_array(id) FROM files WHERE path = taken_from)"
                )
    if missing("planned", "aside"):
        for column in ("zone TEXT", "zone_from TEXT", "aside INTEGER"):
            con.execute(f"ALTER TABLE planned ADD COLUMN {column}")
    con.commit()


def get_state(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_state(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO state VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
