"""Decide what is missing or doubtful about each file."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, time, timedelta
from pathlib import Path

from . import suggest
from .names import named_time, sent
from .timeline import Timeline, store

LABELS = {
    "missing_date": "No date",
    "missing_place": "No place",
    "odd_date": "Unusual date format",
    "after_sent": "Dated after it was sent",
    "name_date": "Differs from filename",
    "future_date": "Date in the future",
    "far_from_phone": "Far from your phone",
    "folder_year": "Year differs from folder",
    "duplicate": "Exact copy",
    "lookalike": "Copy of a better photo",
    "unreadable": "Can't be read",
}


def refresh(con: sqlite3.Connection, now: datetime | None = None) -> None:
    """Rebuild every issue and suggestion from stored metadata. Cheap, so there is no partial update."""
    now = now or datetime.now()
    rows = con.execute("SELECT * FROM files WHERE gone = 0 ORDER BY first_seen, id").fetchall()

    history = store(Path(con.execute("PRAGMA database_list").fetchone()["file"]))
    timeline = Timeline(history) if history.exists() else None
    if timeline:
        # Slow the first time, so do it before the first change locks the database.
        timeline.prepare(datetime.fromisoformat(row["taken"]) for row in rows if row["taken"])

    folder_days: dict[str, set[str]] = {}
    originals: dict[str, sqlite3.Row] = {}
    for row in rows:
        if row["taken"]:
            folder_days.setdefault(row["folder"], set()).add(row["taken"][:10])
        originals.setdefault(row["fingerprint"], row)

    con.execute("DELETE FROM copies WHERE exact = 1 OR file_id NOT IN (SELECT id FROM files WHERE gone = 0) "
                "OR original_id NOT IN (SELECT id FROM files WHERE gone = 0)")  # fmt: skip
    paths = {row["id"]: row["path"] for row in rows}
    lookalikes = {row["file_id"]: paths[row["original_id"]] for row in con.execute("SELECT * FROM copies WHERE dismissed = 0")}
    issues: list[tuple[int, str, str]] = []
    for row in rows:
        found = dict(json.loads(row["meta_issues"]))
        name = row["path"].rsplit("/", 1)[-1]
        if row["taken"]:
            _check_date(found, row, name, now)
        else:
            found["missing_date"] = _date_hint(name, folder_days.get(row["folder"], set()))
        if row["lat"] is None:
            found["missing_place"] = "No location stored"
        elif timeline and (far := _far_from_phone(timeline, row, found)):
            found["far_from_phone"] = far
        original = originals[row["fingerprint"]]
        if original["id"] != row["id"]:
            found["duplicate"] = f"Same content as {original['path']}"
            con.execute("INSERT OR REPLACE INTO copies (file_id, original_id, exact) VALUES (?, ?, 1)", (row["id"], original["id"]))
        elif row["id"] in lookalikes:
            found["lookalike"] = f"Looks the same as {lookalikes[row['id']]}, which is a larger file"
        issues += [(row["id"], code, detail) for code, detail in found.items()]

    con.execute("DELETE FROM issues")
    con.executemany("INSERT INTO issues VALUES (?, ?, ?)", issues)
    suggest.refresh(con, timeline)
    if timeline:
        timeline.close()


def _check_date(found: dict, row: sqlite3.Row, name: str, now: datetime) -> None:
    taken = datetime.fromisoformat(row["taken"])
    # One day of slack: the sender may be in a time zone ahead of the receiver.
    slack = timedelta(days=1)
    chat = sent(name)
    if chat and taken.date() > chat[0] + slack:
        found["after_sent"] = f"Dated {taken.date()}, but {chat[1]} sent it on {chat[0]}"
    named = named_time(name)
    if named and named[0] <= now + slack:
        when, exact = named
        # The same slack covers cameras and phones set to another time zone.
        if abs(taken - when) > slack if exact else abs(taken.date() - when.date()) > slack:
            found["name_date"] = f"Dated {taken}, but the filename says {when if exact else when.date()}"
        elif exact and taken.date() == when.date() and (taken.hour % 12, taken.minute, taken.second) == (0, 0, 0) and abs(taken - when) > timedelta(hours=1):
            found["name_date"] = f"The time is exactly {taken:%H:%M}, which is often a placeholder. The filename says {when:%H:%M:%S}"
    if taken > now + slack:
        found["future_date"] = f"Dated {taken.date()}"
    # A filename that agrees with the date settles it.
    if not suggest.in_folder_year(row["folder"], taken) and not (named and "name_date" not in found):
        years = [int(year) for year in suggest.YEAR.findall(row["folder"])]
        label = " to ".join(str(year) for year in sorted({min(years), max(years)}))
        found["folder_year"] = f"Dated {taken.year}, but the folder says {label}"


def _far_from_phone(timeline: Timeline, row: sqlite3.Row, found: dict) -> str | None:
    """A place set by hand that is far from where the user's phone was. A recorded one is right, also when someone else took the photo."""
    if row["kind"] != "photo" or not row["taken"] or row["place_trust"] == "recorded" or {"after_sent", "name_date", "future_date"} & found.keys():
        return None
    taken = datetime.fromisoformat(row["taken"])
    if taken.time() == time(12):  # only the day is known
        return None
    spot = suggest.phone_at(timeline, taken)
    if not spot or not spot.sure or not spot.zone_known:
        return None
    km = suggest.apart((row["lat"], row["lon"]), (spot.lat, spot.lon))
    if km <= suggest.SAME_AREA_KM:
        return None
    return f"Your phone was {km:,.0f} km from this place then (Google Timeline). The place or the date may be wrong, or someone else took it"


def _date_hint(name: str, days: set[str]) -> str:
    if chat := sent(name):
        return f"{chat[1]} sent it on {chat[0]}, so it was taken that day or earlier"
    if named := named_time(name):
        return f"The filename suggests {named[0] if named[1] else named[0].date()}"
    if days:
        first, last = min(days), max(days)
        span = f"on {first}" if first == last else f"from {first} to {last}"
        return f"Other files in this folder are {span}"
    return "No clues in the filename or folder"
