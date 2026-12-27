"""Where the user's phone was, from a Google Timeline export. Read and kept on this computer only."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import accumulate
from pathlib import Path
from zoneinfo import ZoneInfo

from . import zones

SCHEMA = """
-- Times are seconds since 1970 in UTC.
CREATE TABLE IF NOT EXISTS moments (minute INTEGER PRIMARY KEY, lat REAL NOT NULL, lon REAL NOT NULL);
CREATE TABLE IF NOT EXISTS visits (start INTEGER NOT NULL, stop INTEGER NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL, PRIMARY KEY (start, stop));
CREATE TABLE IF NOT EXISTS zones (lat REAL NOT NULL, lon REAL NOT NULL, name TEXT NOT NULL, PRIMARY KEY (lat, lon));
"""
NUMBERS = re.compile(r"-?\d+(?:\.\d+)?")
TOO_ROUGH = 1000  # metres: such a fix comes from a distant phone mast
LONGEST_VISIT = 60 * 86400
NEAR = 30 * 60
AWAY = 10 * 3600


@dataclass
class Spot:
    lat: float
    lon: float
    gap: int  # seconds between the photo and the phone's nearest fix, 0 during a visit
    visit: bool
    sure: bool  # whether the fixes before and after allow no other area
    zone_known: bool


def store(database: Path) -> Path:
    """The timeline belongs to a person, so all libraries in one data folder share it."""
    folder = database.parent
    return (folder.parent.parent if folder.parent.name == "libraries" else folder) / "timeline.db"


def connect(path: Path) -> sqlite3.Connection:
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))  # a location history is nobody else's business
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def load(export: Path, path: Path) -> int:
    """Add an export to what earlier ones held. Returns how many fixes and visits it has."""
    try:
        with open(export, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (ValueError, UnicodeDecodeError) as error:
        raise ValueError("This isn't a Google Timeline export. It should be Timeline.json or location-history.json, not a .zip file.") from error
    moments, visits = {}, []
    try:
        for start, stop, lat, lon in _entries(data):
            if not (abs(lat) <= 90 and abs(lon) <= 180) or (lat == 0 and lon == 0) or stop < start:
                continue
            if stop - start > 60:
                visits.append((start, stop, lat, lon))
                moments[stop // 60] = (lat, lon)
            moments[start // 60] = (lat, lon)
    except (AttributeError, TypeError) as error:
        raise ValueError("This file looks like JSON, but not like a Google Timeline export.") from error
    if not moments:
        raise ValueError("No places found in this file. Export your Timeline from the phone again, and check that Timeline is on.")
    con = connect(path)
    try:
        con.executemany("INSERT OR REPLACE INTO moments VALUES (?, ?, ?)", ((minute, *place) for minute, place in moments.items()))
        con.executemany("INSERT OR REPLACE INTO visits VALUES (?, ?, ?, ?)", visits)
        con.commit()
    finally:
        con.close()
    return len(moments)


def _entries(data) -> Iterator[tuple[int, int, float, float]]:
    """(start, stop, latitude, longitude) from any of Google's four formats."""
    if isinstance(data, list):  # iPhone
        yield from _segments(data)
        return
    yield from _segments(data.get("semanticSegments") or [])  # Android
    for signal in data.get("rawSignals") or []:
        position = signal.get("position") or {}
        if (position.get("accuracyMeters") or 0) <= TOO_ROUGH:
            yield from _fix(position.get("timestamp"), position.get("LatLng") or position.get("latLng"))
    for each in data.get("locations") or []:  # Records.json, from Google Takeout before 2025
        if (each.get("accuracy") or 0) <= TOO_ROUGH:
            yield from _fix(each.get("timestamp") or each.get("timestampMs"), _e7(each))
    for each in data.get("timelineObjects") or []:  # monthly files, also from Takeout
        if visit := each.get("placeVisit"):
            duration = visit.get("duration") or {}
            yield from _fix(duration.get("startTimestamp"), _e7(visit.get("location") or {}), duration.get("endTimestamp"))
        if move := each.get("activitySegment"):
            duration = move.get("duration") or {}
            yield from _fix(duration.get("startTimestamp"), _e7(move.get("startLocation") or {}))
            yield from _fix(duration.get("endTimestamp"), _e7(move.get("endLocation") or {}))
            for point in (move.get("simplifiedRawPath") or {}).get("points") or []:
                yield from _fix(point.get("timestamp") or point.get("timestampMs"), _e7(point))


def _segments(segments: list) -> Iterator[tuple[int, int, float, float]]:
    for segment in segments:
        start, stop = segment.get("startTime"), segment.get("endTime")
        if visit := segment.get("visit"):
            yield from _fix(start, (visit.get("topCandidate") or {}).get("placeLocation"), stop)
        if move := segment.get("activity"):
            yield from _fix(start, move.get("start"))
            yield from _fix(stop, move.get("end"))
        for point in segment.get("timelinePath") or []:
            when = point.get("time")
            if not when and (began := _seconds(start)) is not None:
                # iPhones store minutes since the segment began.
                when = began + 60 * float(point.get("durationMinutesOffsetFromStartTime") or 0)
            yield from _fix(when, point.get("point"))


def _fix(start, place, stop=None) -> Iterator[tuple[int, int, float, float]]:
    begin = _seconds(start)
    end = _seconds(stop) if stop else begin
    spot = _place(place)
    if begin is not None and end is not None and spot:
        yield begin, end, *spot


def _seconds(value) -> int | None:
    if value is None or isinstance(value, (int, float)):
        return None if value is None else int(value)
    if value.isdecimal():
        return int(value) // 1000
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return int((when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp())


def _place(value) -> tuple[float, float] | None:
    """ "48.8°, 2.2°" on Android, "geo:48.8,2.2" on iPhones, or a pair of numbers."""
    if isinstance(value, dict):
        value = value.get("latLng") or value.get("LatLng")
    if isinstance(value, tuple):
        return value
    numbers = NUMBERS.findall(value or "")
    return (float(numbers[0]), float(numbers[1])) if len(numbers) == 2 else None


def _e7(value: dict) -> tuple[float, float] | None:
    lat, lon = (value.get(f"{name}E7", value.get(f"{short}E7")) for name, short in (("latitude", "lat"), ("longitude", "lng")))
    if lat is None or lon is None:
        return None
    # Some old exports wrapped around at 32 bits.
    lat, lon = (each - 2**32 if each > limit else each for each, limit in ((lat, 90e7), (lon, 180e7)))
    return lat / 1e7, lon / 1e7


def about(path: Path) -> dict | None:
    """What is stored, for the page."""
    if not path.exists():
        return None
    con = connect(path)
    try:
        count, first, last = con.execute("SELECT count(*), min(minute), max(minute) FROM moments").fetchone()
        if not count:
            return None
        first, last = (str(datetime.fromtimestamp(each * 60, timezone.utc).date()) for each in (first, last))
        return {"count": count, "first": first, "last": last}
    finally:
        con.close()


class Timeline:
    """Answers where the phone was at a local time."""

    def __init__(self, path: Path):
        self.con = connect(path)
        self.minutes, self.places = [], []
        for minute, lat, lon in self.con.execute("SELECT minute, lat, lon FROM moments ORDER BY minute"):
            self.minutes.append(minute)
            self.places.append((lat, lon))
        self.visits = [tuple(row) for row in self.con.execute("SELECT start, stop, lat, lon FROM visits ORDER BY start")]
        self.starts = [visit[0] for visit in self.visits]
        # The latest end so far, to know when looking further back is useless.
        self.ends = list(accumulate((visit[1] for visit in self.visits), max))
        self.zones = {(row["lat"], row["lon"]): row["name"] for row in self.con.execute("SELECT * FROM zones")}

    def close(self) -> None:
        self.con.close()

    def prepare(self, times: Iterable[datetime]) -> None:
        """Look up the time zones for many photos at once, which is much faster than one by one."""
        here, cells = zones.here(), set()
        for taken in times:
            at = int(zones.utc(taken, here).timestamp())
            cells |= {_cell(*each[1:]) for each in self._around(at) if abs(each[0] - at) <= 2 * 86400}
        missing = sorted(cells - self.zones.keys())
        for cell, name in zip(missing, zones.many(missing), strict=True):
            self._keep(cell, name)
        self.con.commit()

    def _keep(self, cell: tuple[float, float], name: str | None) -> None:
        self.zones[cell] = name
        if name:
            self.con.execute("INSERT OR REPLACE INTO zones VALUES (?, ?, ?)", (*cell, name))

    def _zone(self, lat: float, lon: float) -> str | None:
        cell = _cell(lat, lon)
        if cell not in self.zones:
            self._keep(cell, zones.at(*cell))
            self.con.commit()  # an open write would block an import
        return self.zones[cell]

    def locate(self, taken: datetime) -> tuple[int, str, bool] | None:
        """The moment in UTC, its time zone, and whether that zone is certain.

        Photos store local time, so the time zone depends on the place, and the place on the time.
        """
        zone = zones.here()
        for _ in range(4):
            at = int(zones.utc(taken, zone).timestamp())
            near = self._around(at)
            if not near:
                return None
            place = min(near, key=lambda each: abs(each[0] - at))
            found = self._zone(place[1], place[2])
            if not found or found == zone:
                return at, zone, bool(found)
            zone = found
        return at, zone, False  # around a flight it may never settle

    def _around(self, at: int) -> list[tuple[int, float, float]]:
        """The last fix before and the first one after."""
        after = bisect_right(self.minutes, at // 60)
        found = [(self.minutes[i] * 60, *self.places[i]) for i in (after - 1, after) if 0 <= i < len(self.minutes)]
        return [each for each in found if abs(each[0] - at) <= LONGEST_VISIT]

    def _staying(self, start: int, stop: int) -> list[tuple[int, int, float, float]]:
        """Visits that overlap a period."""
        found, i = [], bisect_right(self.starts, stop) - 1
        while i >= 0 and self.ends[i] >= start and self.starts[i] >= start - LONGEST_VISIT:
            if self.visits[i][1] >= start:
                found.append(self.visits[i])
            i -= 1
        return found[::-1]

    def at(self, taken: datetime, distance_km, same_area: float) -> Spot | None:
        """Where the phone was at a local time."""
        if not (found := self.locate(taken)):
            return None
        at, _, known = found
        if staying := self._staying(at, at):
            visit = min(staying, key=lambda each: each[1] - each[0])
            return Spot(visit[2], visit[3], 0, True, True, known)
        near = self._around(at)
        nearest = min(near, key=lambda each: abs(each[0] - at))
        gap = abs(nearest[0] - at)
        both = len(near) == 2 and all(abs(each[0] - at) <= AWAY for each in near)
        same = both and distance_km(near[0][1:], near[1][1:]) <= same_area
        if gap > (AWAY if same else 2 * 3600):
            return None
        return Spot(nearest[1], nearest[2], gap, False, same or gap <= NEAR, known)

    def _between(self, start: int, stop: int) -> list[tuple[int, tuple[float, float]]]:
        first, last = bisect_left(self.minutes, start // 60), bisect_right(self.minutes, stop // 60)
        return list(zip(self.minutes[first:last], self.places[first:last], strict=True))

    def day(self, day: datetime) -> tuple[list[tuple[float, float]], tuple[float, float]] | None:
        """Every place of one local day, and the one where the phone stayed longest."""
        if not (found := self.locate(day.replace(hour=12, minute=0, second=0))):
            return None
        start, stop = found[0] - 43200, found[0] + 43200
        stays = [(min(end, stop) - max(begin, start), lat, lon) for begin, end, lat, lon in self._staying(start, stop)]
        spots = [place for _, place in self._between(start, stop)] + [each[1:] for each in stays]
        if not spots:
            return None
        return spots, max(stays)[1:] if stays else spots[len(spots) // 2]

    def track(self, middle: datetime, hours: float) -> dict:
        """The phone's path around a local time, with times as clocks there showed them, for the map."""
        if not (found := self.locate(middle)):
            return {"points": [], "stays": []}
        at, zone, _ = found
        start, stop = at - int(hours * 3600), at + int(hours * 3600)

        def clock(second: int) -> str:
            return f"{datetime.fromtimestamp(second, ZoneInfo(zone)):%Y-%m-%d %H:%M}"

        fixes = self._between(start, stop)
        fixes = fixes[:: -(-len(fixes) // 400) or 1]
        return {
            "points": [{"lat": place[0], "lon": place[1], "at": clock(minute * 60)} for minute, place in fixes],
            "stays": [{"lat": lat, "lon": lon, "from": clock(begin), "to": clock(end)} for begin, end, lat, lon in self._staying(start, stop) if end - begin >= 300],
        }


def _cell(lat: float, lon: float) -> tuple[float, float]:
    return round(lat * 5) / 5, round(lon * 5) / 5
