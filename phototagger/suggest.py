"""Suggest missing dates and places from the rest of the library. No AI and no network: only times, folders, names and the phone's timeline."""

from __future__ import annotations

import bisect
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from . import names
from .timeline import Spot, Timeline

STRONG, FAIR, WEAK = "strong", "fair", "weak"
SAME_AREA_KM = 50  # "the right trip" is precise enough
PLACEHOLDER = 100  # this many files with one exact time were stamped, not taken, then
YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")
SHOWN = 4  # example photos kept with each suggestion
NOON = timedelta(hours=12)
LONGEST_STAY = timedelta(days=30)  # further apart, being in one area twice says little about the time between


@dataclass
class Record:
    id: int
    path: str
    kind: str = "photo"
    taken: datetime | None = None
    lat: float | None = None
    lon: float | None = None
    recorded: bool = False  # the place came from the device, not from a person
    doubtful: str | None = None  # the issue that makes its date worth correcting

    @property
    def usable(self) -> bool:
        """Whether its date is evidence for other photos. A folder's year alone is too weak to rule a date out."""
        return self.taken is not None and self.doubtful in (None, "folder_year")

    @property
    def folder(self) -> str:
        return self.path.rpartition("/")[0]

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]


@dataclass
class DateGuess:
    taken: datetime
    level: str
    reason: str
    day_only: bool = True
    sources: list[int] = field(default_factory=list)  # photos it rests on, best first


@dataclass
class PlaceGuess:
    lat: float
    lon: float
    level: str
    reason: str
    sources: list[int]


def distance_km(a: Record, b: Record) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(min(1, math.sqrt(h)))


def gap_text(delta: timedelta) -> str:
    minutes = round(abs(delta).total_seconds() / 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    if minutes < 48 * 60:
        return f"{round(minutes / 60)} h"
    days = round(minutes / 1440)
    return f"{days} days" if days < 730 else f"{round(days / 365.25)} years"


class Library:
    """Everything known, arranged for quick lookups."""

    def __init__(self, records: list[Record]):
        stamps = Counter(r.taken for r in records if r.taken)
        self.dated = [r for r in records if r.usable and stamps[r.taken] < PLACEHOLDER]
        self.folder_days: dict[str, Counter] = defaultdict(Counter)
        self.day_files: dict[tuple[str, date], list[Record]] = defaultdict(list)
        for r in self.dated:
            self.folder_days[r.folder][r.taken.date()] += 1
            self.day_files[r.folder, r.taken.date()].append(r)
        # Video times are often UTC, so they don't vouch for when something was where.
        self.placed = sorted((r for r in self.dated if r.lat is not None and r.kind == "photo"), key=lambda r: r.taken)
        self.times = [r.taken for r in self.placed]
        self.folder_places: dict[str, list[Record]] = defaultdict(list)
        self.tree_places: dict[str, list[Record]] = defaultdict(list)  # with everything in subfolders
        for r in records:
            if r.lat is not None:
                self.folder_places[r.folder].append(r)
                for folder in _above(r.folder, 99):
                    self.tree_places[folder].append(r)

    def between(self, start: datetime, end: datetime, skip) -> list[Record]:
        found = self.placed[bisect.bisect_left(self.times, start) : bisect.bisect_right(self.times, end)]
        return [r for r in found if not skip(r)]


def guess_date(library: Library, r: Record) -> DateGuess | None:
    if r.doubtful == "odd_date":
        return DateGuess(r.taken, STRONG, "The same date, rewritten in the standard format", day_only=False)
    if named := names.named_time(r.name):
        taken, exact = named
        what = "date and time are" if exact else "day is"
        if r.taken:
            return DateGuess(taken, FAIR, f"The {what} in the filename, which disagrees with the date in the file", not exact)
        return DateGuess(taken, STRONG, f"The {what} in the filename", not exact)

    def seen(day: date) -> list[int]:
        """A few of this folder's files from that day, to show as evidence."""
        return [other.id for other in library.day_files[r.folder, day] if other.id != r.id][:SHOWN]

    days = library.folder_days.get(r.folder, Counter()).copy()
    if r.usable:
        days[r.taken.date()] -= 1
        days = +days
    if r.doubtful == "folder_year":
        days = Counter({day: count for day, count in days.items() if in_folder_year(r.folder, day)})
    if chat := names.sent(r.name):
        sent, app = chat
        before = [day for day in days if timedelta(0) <= sent - day <= timedelta(days=7)]
        if sent in before:
            return DateGuess(_noon(sent), FAIR, f"{app} sent it that day, and other files in this folder are from that day", sources=seen(sent))
        if before:
            day = max(before)
            return DateGuess(_noon(day), WEAK, f"{app} sent it on {sent}. Other files in this folder are from {day}, shortly before", sources=seen(day))
        return DateGuess(_noon(sent), WEAK, f"The day {app} sent it. It could be older")
    if not days:
        return None
    first, last = min(days), max(days)
    if first == last:
        return DateGuess(_noon(first), FAIR, "The other dated files in this folder are from that day", sources=seen(first))
    if last - first <= timedelta(days=3):
        day = days.most_common(1)[0][0]
        return DateGuess(_noon(day), WEAK, f"This folder covers {first} to {last}, and most files are from that day", sources=seen(day))
    return None


def _above(folder: str, levels: int) -> list[str]:
    """The folders that hold this one, nearest first. The library itself is left out: it says nothing about a place."""
    found = []
    while "/" in folder and len(found) < levels:
        folder = folder.rpartition("/")[0]
        found.append(folder)
    return found


def guess_place(library: Library, r: Record, when: DateGuess | None, skip=lambda other: False) -> PlaceGuess | None:
    """Use the date in the file, or a guessed one. `skip` hides records, for testing."""

    def hidden(other: Record) -> bool:
        return other.id == r.id or skip(other)

    guess = None
    if when:
        guess = _by_time(library, r, when, hidden)
        if guess and when.level == WEAK:
            guess.level = WEAK
            guess.reason += ". The date is uncertain too"
    folder = [p for p in library.folder_places.get(r.folder, []) if not hidden(p)]
    centre = _middle(folder)
    # One or two files are too few to say what a whole folder is about.
    together = len(folder) >= 3 and _agree(centre, folder)
    if guess:
        near = Record(0, "", lat=guess.lat, lon=guess.lon)
        if together and distance_km(centre, near) <= SAME_AREA_KM:
            guess.reason += ". The rest of this folder is from the same area"
            guess.level = {WEAK: FAIR, FAIR: STRONG, STRONG: STRONG}[guess.level]
        elif together:
            guess.reason += ". But the rest of this folder is from somewhere else"
            guess.level = WEAK
        return guess
    if together:
        return PlaceGuess(centre.lat, centre.lon, FAIR, f"All {len(folder)} files with a place in this folder are from one area", _examples(centre, folder))
    if len(folder) >= 3:
        return None  # this folder's own files already disagree
    for name in _above(r.folder, 2):
        around = [p for p in library.tree_places.get(name, []) if not hidden(p)]
        centre = _middle(around)
        if len(around) >= 3 and _agree(centre, around):
            return PlaceGuess(centre.lat, centre.lon, WEAK, f"All {len(around)} files with a place in {name} are from one area", _examples(centre, around))
    return None


def apart(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Kilometres between two (latitude, longitude) pairs."""
    return distance_km(Record(0, "", lat=a[0], lon=a[1]), Record(0, "", lat=b[0], lon=b[1]))


def phone_at(timeline: Timeline, taken: datetime) -> Spot | None:
    return timeline.at(taken, apart, SAME_AREA_KM)


def guess_from_phone(timeline: Timeline, r: Record, when: DateGuess) -> PlaceGuess | None:
    """Where the user's phone was. It wasn't always with the person who took the photo."""

    if when.day_only or r.kind == "video":  # video times are often UTC, so only their day is certain
        found = timeline.day(when.taken)
        if not found:
            return None
        spots, longest = found
        if sum(apart(longest, spot) <= SAME_AREA_KM for spot in spots) >= 0.9 * len(spots):
            guess = PlaceGuess(*longest, FAIR, f"Your phone was in this area all day on {when.taken.date()} (Google Timeline)", [])
        else:
            guess = PlaceGuess(*longest, WEAK, f"Your phone was in several areas on {when.taken.date()}, and stayed here longest (Google Timeline)", [])
    else:
        spot = phone_at(timeline, when.taken)
        if not spot:
            return None
        level = STRONG if spot.visit or spot.gap <= 1800 else FAIR if spot.sure else WEAK
        reason = "Your phone was at this place then" if spot.visit else f"Your phone was here within {gap_text(timedelta(seconds=spot.gap))} of this {r.kind}"
        guess = PlaceGuess(spot.lat, spot.lon, level, f"{reason} (Google Timeline)", [])
        if not spot.zone_known:
            guess.level = _lower(guess.level, FAIR)
            guess.reason += ", if the photo's clock was on this computer's time zone"
    if when.level == WEAK:
        guess.reason += ". The date is uncertain too"
    guess.level = _lower(guess.level, when.level)
    return guess


RANK = {WEAK: 0, FAIR: 1, STRONG: 2}


def _lower(a: str, b: str) -> str:
    return min(a, b, key=RANK.get)


def combine(photos: PlaceGuess | None, phone: PlaceGuess | None) -> PlaceGuess | None:
    """Weigh what other photos say against where the phone was."""
    if not (photos and phone):
        return photos or phone
    away = distance_km(Record(0, "", lat=photos.lat, lon=photos.lon), Record(0, "", lat=phone.lat, lon=phone.lon))
    ahead = RANK[phone.level] - RANK[photos.level]
    if away <= SAME_AREA_KM:
        level = max(photos.level, phone.level, key=RANK.get)
        phone.level = level if level != WEAK else FAIR
        phone.reason += ". Your other photos point to the same area"
        phone.sources = photos.sources
        return phone
    best = phone if ahead >= 0 else photos
    best.reason += ". But your other photos point somewhere else" if best is phone else ". But your phone was somewhere else then (Google Timeline)"
    if abs(ahead) < 2:
        best.level = WEAK
    return best


def _by_time(library: Library, r: Record, when: DateGuess, hidden) -> PlaceGuess | None:
    if when.day_only or r.kind == "video":
        # Only the day is certain, so ask where the library was that day.
        start = datetime.combine(when.taken.date(), datetime.min.time())
        found = library.between(start, start + timedelta(days=1, seconds=-1), hidden)
        if found:
            centre = _middle(found)
            if _agree(centre, found):
                level, few = _support(FAIR, found)
                return _place(centre, level, f"Your photos from {when.taken.date()} are all from one area{few}", _examples(centre, found))
            return _place(centre, WEAK, f"Your photos from {when.taken.date()} are from several places, and most are here", _examples(centre, found))
    else:
        found = library.between(when.taken - NOON, when.taken + NOON, hidden)
        if found:
            nearest = min(abs(p.taken - when.taken) for p in found)
            # A phone-recorded place wins over a hand-set one that is about as close in time.
            close = [p for p in found if abs(p.taken - when.taken) <= max(2 * nearest, timedelta(minutes=30))]
            best = min(close, key=lambda p: (not p.recorded, abs(p.taken - when.taken)))
            gap = abs(best.taken - when.taken)
            level, few = _support(STRONG if gap <= timedelta(hours=2) else FAIR, found)
            others = sorted((p for p in found if p is not best and distance_km(p, best) <= SAME_AREA_KM), key=lambda p: abs(p.taken - when.taken))
            return _place(best, level, f"Taken {gap_text(gap)} apart from {best.name}{few}", [best, *others[: SHOWN - 1]])
    # Nothing that day: the same area shortly before and after means you were still there.
    before = library.between(when.taken - LONGEST_STAY, when.taken, hidden)[-1:]
    after = library.between(when.taken, when.taken + LONGEST_STAY, hidden)[:1]
    if before and after and distance_km(before[0], after[0]) <= SAME_AREA_KM:
        gap = max(when.taken - before[0].taken, after[0].taken - when.taken)
        return _place(before[-1], FAIR if gap <= timedelta(days=3) else WEAK, f"Same area {gap_text(when.taken - before[-1].taken)} before and {gap_text(after[0].taken - when.taken)} after", [before[-1], after[0]])
    return None


def _support(level: str, found: list[Record]) -> tuple[str, str]:
    """Be more careful, and say so, when the guess rests on one or two photos."""
    if len(found) > 2:
        return level, ""
    count = "only one photo" if len(found) == 1 else "only two photos"
    return {STRONG: FAIR, FAIR: WEAK}[level], f", but {count} from then can back this up"


def _place(source: Record, level: str, reason: str, sources: list) -> PlaceGuess:
    return PlaceGuess(source.lat, source.lon, level, reason, [s.id if isinstance(s, Record) else s for s in sources])


def _examples(centre: Record, found: list[Record]) -> list[int]:
    """The chosen photo, then a few others from the same area, spread out so they aren't one burst."""
    near = [r for r in found if r is not centre and distance_km(centre, r) <= SAME_AREA_KM]
    return [centre.id, *(r.id for r in near[:: max(1, len(near) // (SHOWN - 1))][: SHOWN - 1])]


def _middle(records: list[Record]) -> Record | None:
    """The real photo closest to all others, so the place is never an average in the sea."""
    if not records:
        return None
    sample = records[:: max(1, len(records) // 40)]
    return min(sample, key=lambda a: sorted(distance_km(a, b) for b in sample)[len(sample) // 2])


def _agree(centre: Record, records: list[Record]) -> bool:
    return sum(distance_km(centre, r) <= SAME_AREA_KM for r in records) >= 0.9 * len(records)


def in_folder_year(folder: str, taken: date) -> bool:
    """A range such as "2019-2021" covers the years between. A folder without a year fits any date."""
    years = [int(year) for year in YEAR.findall(folder)]
    return not years or min(years) <= taken.year <= max(years)


def _noon(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12)


def refresh(con: sqlite3.Connection, timeline: Timeline | None = None) -> None:
    """Rebuild all suggestions from stored metadata, issues and the phone's timeline."""
    issues: dict[int, set[str]] = defaultdict(set)
    for row in con.execute("SELECT file_id, code FROM issues"):
        issues[row["file_id"]].add(row["code"])
    records = []
    for row in con.execute("SELECT * FROM files WHERE gone = 0"):
        doubtful = next((code for code in ("name_date", "odd_date", "after_sent", "future_date", "folder_year") if code in issues[row["id"]]), None)
        records.append(
            Record(row["id"], row["path"], row["kind"], row["taken"] and datetime.fromisoformat(row["taken"]),
                   row["lat"], row["lon"], row["place_trust"] == "recorded", doubtful)
        )  # fmt: skip
    library = Library(records)
    found = []
    for r in records:
        dating = guess_date(library, r) if r.taken is None or r.doubtful else None
        if dating and r.doubtful == "folder_year" and (dating.taken.date() == r.taken.date() or not in_folder_year(r.folder, dating.taken)):
            dating = None
        placing = None
        if r.lat is None:
            # Noon exactly is how a day without a known time is stored.
            known = DateGuess(r.taken, STRONG, "", r.taken.time() == time(12)) if r.usable else dating
            placing = guess_place(library, r, known)
            if timeline and known:
                placing = combine(placing, guess_from_phone(timeline, r, known))
        if dating or placing:
            found.append(
                (r.id, placing and placing.lat, placing and placing.lon, placing and placing.level,
                 placing and placing.reason, dating and str(dating.taken), dating and dating.level,
                 dating and dating.reason, json.dumps(placing.sources) if placing else None,
                 json.dumps(dating.sources) if dating else None)
            )  # fmt: skip
    con.execute("DELETE FROM suggestions")
    con.executemany("INSERT INTO suggestions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", found)
