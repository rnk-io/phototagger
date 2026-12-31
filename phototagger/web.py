"""The review page and its small JSON API."""

from __future__ import annotations

import base64
import bisect
import hmac
import json
import math
import shutil
import sqlite3
import subprocess
import threading
from collections import Counter
from datetime import datetime, time, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import db, metadata, names, rules, session, suggest, timeline, zones
from .app import App, drives, folders
from .config import Config, ConfigError

STATIC = Path(__file__).parent / "static"
PAGE_SIZE = 60
LARGEST_EXPORT = 1 << 30
DOUBTFUL = ("after_sent", "future_date", "name_date")  # issues that make a date useless for comparing
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# Not an official interface: Google Lens accepts an uploaded picture here, but may change it.
LENS = "https://lens.google.com/v3/upload"
TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

# A suggestion counts until its value is planned.
OPEN_PLACE = "(s.lat IS NOT NULL AND p.lat IS NULL)"
OPEN_DATE = "(s.taken IS NOT NULL AND p.taken IS NULL)"
SUGGESTED = f"({OPEN_PLACE} OR {OPEN_DATE})"
# Strong only when every open part is strong, so a weak date can't hide behind a strong place.
STRONG = (
    f"({SUGGESTED} AND (NOT {OPEN_PLACE} OR s.place_level = 'strong') AND (NOT {OPEN_DATE} OR s.date_level = 'strong'))"
)


def _within(scope: str) -> tuple[str, list[str]]:
    """SQL for the files in one folder and its subfolders."""
    return ("(folder = ? OR instr(folder, ?) = 1)", [scope, f"{scope}/"]) if scope else ("1", [])


def summary(app: App, videos: bool = False) -> dict:
    """What the page shows around the list. With `videos`, the counts leave out photos."""
    running = {
        "library": str(app.config.library) if app.config else None,
        "folder": str(app.config.library / app.scope) if app.config else None,
        "timeline": timeline.about(app.root / "timeline.db"),
        "scanning": app.scanning,
        "scan": app.scan_progress,
        "stopping": app.stopping,
        "stopped": app.stopped,
        "error": app.error,
        "writing": app.writing,
        "written": app.written,
        "outcome": app.outcome,
        "data": str(app.config.data) if app.config else None,
        "portable": app.shared is not None,
    }
    if not app.config:
        return running
    con = db.connect(app.config.db_path)
    try:
        counts: dict[str, dict] = {}
        inside, folder = _within(app.scope)
        for status in ("new", "existing"):
            where = "status = ? AND gone = 0" + (" AND kind = 'video'" if videos else "") + f" AND {inside}"
            total = con.execute(f"SELECT count(*) FROM files WHERE {where}", (status, *folder)).fetchone()[0]
            flagged = con.execute(
                f"SELECT count(DISTINCT file_id) FROM issues JOIN files ON id = file_id WHERE {where}",
                (status, *folder),
            ).fetchone()[0]
            codes = con.execute(
                f"SELECT code, count(*) n FROM issues JOIN files ON id = file_id WHERE {where} "
                "GROUP BY code ORDER BY n DESC",
                (status, *folder),
            ).fetchall()
            suggested, strong = con.execute(
                f"SELECT coalesce(sum({SUGGESTED}), 0), coalesce(sum({STRONG}), 0) FROM suggestions s "
                "JOIN files f ON f.id = s.file_id LEFT JOIN planned p ON p.file_id = s.file_id "
                f"WHERE {where}",
                (status, *folder),
            ).fetchone()
            counts[status] = {
                "total": total,
                "flagged": flagged,
                "suggested": suggested,
                "strong": strong,
                "issues": [{"code": r["code"], "label": rules.LABELS[r["code"]], "count": r["n"]} for r in codes],
            }
        planned = con.execute("SELECT count(*) FROM planned JOIN files ON id = file_id WHERE gone = 0").fetchone()[0]
        result = db.get_state(con, "last_result")
        return running | {
            "counts": counts,
            "planned": planned,
            "aside": con.execute("SELECT count(*) FROM planned JOIN files ON id = file_id WHERE gone = 0 AND aside IS NOT NULL").fetchone()[0],
            "ready": [r[0] for r in con.execute(
                "SELECT id FROM planned JOIN files ON id = file_id WHERE gone = 0")],
            "sidecars": sum(Path(r[0]).suffix.lower() in metadata.SIDECAR for r in con.execute(
                "SELECT path FROM planned JOIN files ON id = file_id WHERE gone = 0 AND aside IS NULL")),
            "readyExisting": con.execute(
                "SELECT count(*) FROM planned JOIN files ON id = file_id WHERE gone = 0 AND status = 'existing'").fetchone()[0],
            "baseline": db.get_state(con, "baseline"),
            "lastScan": db.get_state(con, "last_scan"),
            "lastResult": json.loads(result) if result else None,
        }
    finally:
        con.close()


def _select(view: str, code: str, search: str, videos: bool, scope: str) -> tuple[str, list]:
    """SQL for the files of a view: new, existing, planned or all. Code "all" includes files without problems."""
    where, args = ["f.gone = 0"], []
    if view == "planned":
        where.append("p.file_id IS NOT NULL")
    else:
        inside, folder = _within(scope)
        where.append(inside)
        args += folder
    if view in ("new", "existing"):
        where.append("f.status = ?")
        args.append(view)
        if code in ("suggested", "strong"):
            where.append(SUGGESTED if code == "suggested" else STRONG)
        elif code != "all":
            where.append("EXISTS (SELECT 1 FROM issues i WHERE i.file_id = f.id AND ? IN ('', i.code))")
            args.append(code)
    if videos:
        where.append("f.kind = 'video'")
    for word in search.split():
        where.append("instr(lower(f.path), lower(?)) > 0")
        args.append(word)
    source = "FROM files f LEFT JOIN planned p ON p.file_id = f.id LEFT JOIN suggestions s ON s.file_id = f.id "
    return f"{source}LEFT JOIN copies c ON c.file_id = f.id AND c.dismissed = 0 WHERE {' AND '.join(where)}", args


PLACE_FROM = {"typed": "you", "phone": "your phone (Google Timeline)"}
ORDERS = {"folder": "f.folder, f.taken IS NULL, f.taken, f.path", "date": "f.taken IS NULL, f.taken DESC, f.path"}


def order(config: Config, view: str, code: str, search: str, videos: bool = False, scope: str = "", sort: str = "folder") -> list[int]:
    """The ids of all files in a view, so the page can step through them."""
    source, args = _select(view, code, search, videos, scope)
    con = db.connect(config.db_path)
    try:
        return [row[0] for row in con.execute(f"SELECT f.id {source} ORDER BY {ORDERS[sort]}", args)]
    finally:
        con.close()


def listing(config: Config, view: str, code: str, search: str, page: int, videos: bool = False, scope: str = "", sort: str = "folder",
            only: list[int] | None = None) -> dict:  # fmt: skip
    """One page of files, or only those with the given ids."""
    source, args = _select(view, code, search, videos, scope)
    if only is not None:
        source, args = f"{source} AND f.id IN (SELECT value FROM json_each(?))", [*args, json.dumps(only)]
    con = db.connect(config.db_path)
    try:
        total = con.execute(f"SELECT count(*) {source}", args).fetchone()[0]
        rows = con.execute(
            f"SELECT f.*, p.file_id plan_id, p.lat plan_lat, p.lon plan_lon, p.place_from, p.taken plan_taken, p.taken_from, "
            "p.place_source plan_place_source, p.date_source plan_date_source, p.zone, p.zone_from, p.aside, c.original_id, c.exact, "
            "s.place_source, s.date_source, "
            "s.lat s_lat, s.lon s_lon, s.place_level, s.place_reason, s.taken s_taken, s.date_level, s.date_reason "
            f"{source} "
            f"ORDER BY {ORDERS[sort]} LIMIT ? OFFSET ?",
            [*args, max(PAGE_SIZE, len(only or [])), page * PAGE_SIZE],
        ).fetchall()
        columns = ("plan_place_source", "plan_date_source", "place_source", "date_source")
        details = _details(con, {each for row in rows for column in columns for each in json.loads(row[column] or "[]")}
                           | {row["original_id"] for row in rows if row["original_id"]})  # fmt: skip

        def sources(value: str | None) -> list[dict]:
            return [details[each] for each in json.loads(value or "[]") if each in details]

        near = _neighbours(con, [row for row in rows if row["lat"] is None and row["plan_lat"] is None and row["s_lat"] is None])
        files = []
        for row in rows:
            issues = con.execute("SELECT code, detail FROM issues WHERE file_id = ?", (row["id"],)).fetchall()
            plan = None
            if row["plan_id"] is not None:
                plan = {"lat": row["plan_lat"], "lon": row["plan_lon"], "placeFrom": row["place_from"],
                        "taken": row["plan_taken"], "takenFrom": row["taken_from"],
                        "placeSources": sources(row["plan_place_source"]), "dateSources": sources(row["plan_date_source"]),
                        "zone": row["zone"], "zoneFrom": row["zone_from"], "aside": bool(row["aside"])}  # fmt: skip
            hints = {}
            if row["s_lat"] is not None and row["plan_lat"] is None:
                hints["place"] = {"lat": row["s_lat"], "lon": row["s_lon"], "level": row["place_level"], "reason": row["place_reason"], "sources": sources(row["place_source"])}
            if row["s_taken"] and not row["plan_taken"]:
                hints["date"] = {"taken": row["s_taken"], "level": row["date_level"], "reason": row["date_reason"], "sources": sources(row["date_source"])}
            files.append(
                _describe(row) | {
                    "status": row["status"], "plan": plan, "hints": hints, "near": near.get(row["id"]),
                    "sidecar": Path(row["path"]).suffix.lower() in metadata.SIDECAR,
                    "copyOf": details.get(row["original_id"]), "exact": bool(row["exact"]),
                    "issues": [{"code": i["code"], "label": rules.LABELS[i["code"]], "detail": i["detail"]} for i in issues],
                }
            )  # fmt: skip
        return {"total": total, "page": page, "pages": -(-total // PAGE_SIZE), "files": files}
    finally:
        con.close()


def _neighbours(con: sqlite3.Connection, rows: list[sqlite3.Row]) -> dict[int, dict]:
    """For files without a suggested place: the last photo with a place before each, and the first one after."""
    if not rows:
        return {}
    doubt = ", ".join(f"'{code}'" for code in DOUBTFUL)
    doubtful = {r[0] for r in con.execute(f"SELECT file_id FROM issues WHERE code IN ({doubt})")}
    placed = [(r["taken"], r["id"]) for r in con.execute(
        "SELECT id, taken FROM files WHERE gone = 0 AND lat IS NOT NULL AND taken IS NOT NULL AND kind = 'photo' ORDER BY taken, id")
        if r["id"] not in doubtful]  # fmt: skip
    stamps = Counter(taken for taken, _ in placed)
    placed = [each for each in placed if stamps[each[0]] < suggest.PLACEHOLDER]
    found = {}
    for row in rows:
        when = _best_date({key: row[key] for key in ("path", "taken", "plan_taken", "s_taken")} | {"doubtful": row["id"] in doubtful})
        if when:
            at = bisect.bisect_left(placed, (str(when), 0))
            found[row["id"]] = when, [each for each in (at - 1, at) if 0 <= each < len(placed)], at
    details = _details(con, {placed[i][1] for _, spots, _ in found.values() for i in spots})
    result = {}
    for file_id, (when, spots, at) in found.items():
        files = []
        for i in spots:
            other = datetime.fromisoformat(placed[i][0])
            side = "Same day" if when.time() == time(12) and other.date() == when.date() else f"{suggest.gap_text(other - when)} {'before' if i < at else 'after'}"
            files.append(details[placed[i][1]] | {"side": side})
        points = [suggest.Record(0, "", lat=each["lat"], lon=each["lon"]) for each in files]
        if files:
            result[file_id] = {"files": files, "km": round(suggest.distance_km(*points)) if len(points) == 2 else None}
    return result


def _describe(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"], "name": row["path"].rsplit("/", 1)[-1], "folder": row["folder"], "kind": row["kind"],
        "taken": row["taken"], "lat": row["lat"], "lon": row["lon"], "placeTrust": row["place_trust"],
        "camera": row["camera"], "version": row["mtime_ns"],
    }  # fmt: skip


def _details(con: sqlite3.Connection, ids: set[int]) -> dict[int, dict]:
    rows = con.execute("SELECT * FROM files WHERE gone = 0 AND id IN (SELECT value FROM json_each(?))", (json.dumps(list(ids)),))
    return {row["id"]: _describe(row) for row in rows}


def _best_date(row: sqlite3.Row | dict) -> datetime | None:
    """When a photo was probably taken: its own date, else a planned or suggested one, else the day it was sent."""
    found = (None if row["doubtful"] else row["taken"]) or row["plan_taken"] or row["s_taken"]
    if found:
        return datetime.fromisoformat(found)
    sent = names.sent_day(row["path"].rsplit("/", 1)[-1])
    return datetime.combine(sent, time(12)) if sent else None


def candidates(config: Config, targets: list[int], place: bool, taken: bool, sort: str, search: str, page: int) -> dict:
    """Photos to copy from, closest in time to the targets first, or from their folders first."""
    where, args = ["f.gone = 0", "f.id NOT IN (SELECT value FROM json_each(?))"], [json.dumps(targets)]
    if place:
        where.append("f.lat IS NOT NULL")
    if taken:
        where.append("f.taken IS NOT NULL")
    for word in search.split():
        where.append("instr(lower(f.path), lower(?)) > 0")
        args.append(word)
    doubt = ", ".join(f"'{code}'" for code in DOUBTFUL)
    doubtful = f"EXISTS (SELECT 1 FROM issues i WHERE i.file_id = f.id AND i.code IN ({doubt}))"
    con = db.connect(config.db_path)
    try:
        wanted = con.execute(
            f"SELECT f.path, f.folder, f.taken, {doubtful} doubtful, p.taken plan_taken, s.taken s_taken FROM files f "
            "LEFT JOIN planned p ON p.file_id = f.id LEFT JOIN suggestions s ON s.file_id = f.id "
            "WHERE f.id IN (SELECT value FROM json_each(?))",
            (json.dumps(targets),),
        ).fetchall()
        times = sorted({when for row in wanted if (when := _best_date(row))})
        folders = {row["folder"] for row in wanted}

        def gap(value: str | None) -> tuple[timedelta, str | None]:
            """How far from the nearest target, for sorting and in words."""
            if not value or not times:
                return timedelta.max, None
            when = datetime.fromisoformat(value)
            at = bisect.bisect_left(times, when)
            options = []
            for near in times[max(0, at - 1) : at + 1]:
                apart = abs(when - near)
                if near.time() == time(12) and near.date() == when.date():
                    # Noon exactly means only the day is known, so minutes from it would mean nothing.
                    options.append((apart + timedelta(hours=12), "Same day"))
                else:
                    options.append((apart, f"{suggest.gap_text(apart)} apart"))
            return min(options)

        found = []
        for row in con.execute(f"SELECT f.id, f.folder, f.taken, {doubtful} doubtful FROM files f WHERE {' AND '.join(where)}", args):
            if row["doubtful"] and taken:
                continue  # a wrong date is not worth copying
            apart, words = gap(None if row["doubtful"] else row["taken"])
            elsewhere = row["folder"] not in folders
            # Without a time to compare, the same folder is the best clue.
            near = apart <= timedelta(days=3) or not elsewhere
            found.append(((elsewhere, apart) if sort == "folder" else (apart, elsewhere), row["id"], words, near))
        found.sort(key=lambda each: each[:2])
        shown = found[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        details = _details(con, {each for _, each, _, _ in shown})
        files = [details[each] | {"apart": words, "near": near} for _, each, words, near in shown if each in details]
        return {"total": len(found), "page": page, "pages": -(-len(found) // PAGE_SIZE), "timed": bool(times), "files": files}
    finally:
        con.close()


def places(config: Config) -> list[dict]:
    """Places already in the library, merged when about 100 m apart, for the map."""
    con = db.connect(config.db_path)
    try:
        rows = con.execute(
            "SELECT lat, lon, folder, count(*) n FROM files WHERE gone = 0 AND lat IS NOT NULL "
            "GROUP BY round(lat, 3), round(lon, 3)"
        )
        return [dict(row) for row in rows]
    finally:
        con.close()


def collection(config: Config, search: str, videos: bool, scope: str) -> dict:
    """Every file with a place, as [id, latitude, longitude], newest first. The page groups them on the map."""
    source, args = _select("all", "", search, videos, scope)
    con = db.connect(config.db_path)
    try:
        rows = con.execute(f"SELECT f.id, f.lat, f.lon {source} ORDER BY {ORDERS['date']}", args).fetchall()
        points = [[row["id"], round(row["lat"], 6), round(row["lon"], 6)] for row in rows if row["lat"] is not None]
        return {"points": points, "without": len(rows) - len(points)}
    finally:
        con.close()


def described(config: Config, ids: list[int]) -> list[dict]:
    """Up to one page of files, in the order asked for."""
    found = {file["id"]: file for file in listing(config, "all", "", "", 0, only=ids[:PAGE_SIZE])["files"]}
    return [found[each] for each in ids if each in found]


def _phone(history: timeline.Timeline, file: dict) -> dict | None:
    """Where the phone was when a file was taken, and how far that is from the file's place."""
    text = (file["plan"] or {}).get("taken") or file["taken"]
    if not text or file["kind"] == "video":  # video times are often UTC
        return None
    taken = datetime.fromisoformat(text)
    spot = None if taken.time() == time(12) else suggest.phone_at(history, taken)
    if not spot:
        return None
    placed = file["plan"] if file["plan"] and file["plan"]["lat"] is not None else file
    km = None if placed["lat"] is None else round(suggest.apart((placed["lat"], placed["lon"]), (spot.lat, spot.lon)), 1)
    return {"lat": spot.lat, "lon": spot.lon, "minutes": spot.gap // 60, "visit": spot.visit, "km": km, "far": km is not None and km > suggest.SAME_AREA_KM}


def around(app: App, file_id: int) -> dict | None:
    """The phone's path around one photo."""
    files = described(app.config, [file_id])
    path = app.root / "timeline.db"
    if not files or not path.exists():
        return None
    text = (files[0]["plan"] or {}).get("taken") or files[0]["taken"]
    if not text:
        return None
    history, taken = timeline.Timeline(path), datetime.fromisoformat(text)
    try:
        whole = files[0]["kind"] == "video" or taken.time() == time(12)
        track = history.track(taken.replace(hour=12, minute=0, second=0) if whole else taken, 12 if whole else 3)
        return track | {"phone": _phone(history, files[0]), "whole": whole}
    finally:
        history.close()


def day(app: App, wanted: str) -> dict:
    """The photos of one day beside the phone's path, and the nearest other days with photos."""
    inside, folder = _within(app.scope)
    con = db.connect(app.config.db_path)
    try:
        source = f"FROM files LEFT JOIN issues i ON i.file_id = id AND i.code = 'far_from_phone' WHERE gone = 0 AND taken IS NOT NULL AND {inside}"
        try:
            chosen = str(datetime.fromisoformat(wanted).date())
        except ValueError:
            latest = con.execute(f"SELECT max(substr(taken, 1, 10)) {source} AND taken <= datetime('now', '+1 day')", folder).fetchone()[0]
            chosen = latest or str(datetime.now().date())
        near = {}
        for name, only in (("", ""), ("Odd", " AND i.code IS NOT NULL")):
            near[f"previous{name}"] = con.execute(f"SELECT max(substr(taken, 1, 10)) {source}{only} AND taken < ?", (*folder, chosen)).fetchone()[0]
            near[f"next{name}"] = con.execute(f"SELECT min(substr(taken, 1, 10)) {source}{only} AND taken >= date(?, '+1 day')", (*folder, chosen)).fetchone()[0]
        ids = [row[0] for row in con.execute(f"SELECT id {source} AND substr(taken, 1, 10) = ? ORDER BY taken, path", (*folder, chosen))]
    finally:
        con.close()
    shown = ids[:400]
    found = {file["id"]: file for file in listing(app.config, "all", "", "", 0, only=shown)["files"]} if shown else {}
    files, track = [found[each] for each in shown if each in found], {"points": [], "stays": []}
    path = app.root / "timeline.db"
    if path.exists():
        history = timeline.Timeline(path)
        try:
            track = history.track(datetime.fromisoformat(f"{chosen} 12:00"), 12)
            files = [file | {"phone": _phone(history, file)} for file in files]
        finally:
            history.close()
    return near | {"date": chosen, "total": len(ids), "files": files, "track": track, "timeline": path.exists()}


def plan_phone(app: App, targets: list[int]) -> dict:
    """Plan the phone's place for each file, by its own date."""
    path, planned = app.root / "timeline.db", 0
    if not path.exists():
        raise ValueError("Add your Google Timeline first, with the button at the top.")
    history = timeline.Timeline(path)
    try:
        for start in range(0, len(targets), PAGE_SIZE):
            for file in described(app.config, targets[start : start + PAGE_SIZE]):
                if spot := _phone(history, file):
                    planned += plan(app.config, [file["id"]], {"lat": spot["lat"], "lon": spot["lon"], "phone": True}, None)
    finally:
        history.close()
    if not planned:
        raise ValueError("Your timeline doesn't say where your phone was then, or only the day is known.")
    return {"planned": planned, "skipped": len(targets) - planned}


def all_metadata(config: Config, file_id: int) -> list[dict] | None:
    """Everything exiftool can read from a file, for looking only."""
    con = db.connect(config.db_path)
    try:
        row = con.execute("SELECT path FROM files WHERE id = ? AND gone = 0", (file_id,)).fetchone()
    finally:
        con.close()
    if not row:
        return None
    result = subprocess.run(
        ["exiftool", "-config", "", "-json", "-G1", "-q", "-q", "-charset", "filename=utf8", "--ExifTool:all", str(config.library / row["path"])],
        capture_output=True, check=False, timeout=30, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        [found] = json.loads(result.stdout.decode("utf-8", "replace"))
    except ValueError:
        return []
    tags = []
    for key, value in found.items():
        group, _, name = key.rpartition(":")
        if group and name not in ("Directory", "FilePermissions", "FileAccessDate", "FileInodeChangeDate"):
            text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            tags.append({"group": group, "name": name, "value": text[:500]})
    return tags


def _typed_date(text: str) -> str:
    try:
        when = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError("That isn't a complete date and time.") from error
    if when.tzinfo or when.year < 1826:  # the year of the first photo
        raise ValueError("That date can't be right for a photo.")
    if when > datetime.now() + timedelta(days=1):
        raise ValueError("That date is in the future.")
    return str(when.replace(microsecond=0))


def plan(config: Config, targets: list[int], place: dict | None, taken: dict | None) -> int:
    """Remember a place, a date or both for these files. Writes to the database only.

    A place is {"file": id} or {"lat": .., "lon": ..}. A date is {"file": id} or {"at": "2026-07-04T10:00:00"}.
    """
    con = db.connect(config.db_path)

    def source(value: dict, column: str) -> sqlite3.Row:
        row = con.execute("SELECT * FROM files WHERE id = ? AND gone = 0", (int(value["file"]),)).fetchone()
        if not row or row[column] is None:
            raise ValueError("That photo has nothing to copy.")
        return row

    try:
        lat = lon = place_from = when = taken_from = place_source = date_source = None
        skip = set()
        if place and "file" in place:
            row = source(place, "lat")
            lat, lon, place_from = row["lat"], row["lon"], row["path"]
            place_source = json.dumps([row["id"]])
            skip.add(row["id"])
        elif place:
            lat, lon, place_from = float(place["lat"]), float(place["lon"]), next((name for key, name in PLACE_FROM.items() if place.get(key)), "the map")
            if not (math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180):
                raise ValueError("Those coordinates are not on the map.")
        if taken and "at" in taken:
            when, taken_from = _typed_date(str(taken["at"])), "you"
        elif taken:
            row = source(taken, "taken")
            when, taken_from = row["taken"], row["path"]
            date_source = json.dumps([row["id"]])
            skip.add(row["id"])
        if lat is None and when is None:
            raise ValueError("Nothing to plan.")
        count = 0
        for target in set(targets) - skip:
            # Planning a date later keeps the place planned earlier, and the other way round.
            count += con.execute(
                "INSERT INTO planned (file_id, lat, lon, place_from, taken, taken_from, created, place_source, date_source) SELECT id, ?, ?, ?, ?, ?, datetime('now', 'localtime'), ?, ? "
                "FROM files WHERE id = ? AND gone = 0 ON CONFLICT (file_id) DO UPDATE SET "
                "lat = coalesce(excluded.lat, lat), lon = coalesce(excluded.lon, lon), "
                "place_from = coalesce(excluded.place_from, place_from), "
                "taken = coalesce(excluded.taken, taken), taken_from = coalesce(excluded.taken_from, taken_from), "
                "place_source = iif(excluded.lat IS NULL, place_source, excluded.place_source), "
                "date_source = iif(excluded.taken IS NULL, date_source, excluded.date_source), "
                "created = excluded.created",
                (lat, lon, place_from, when, taken_from, place_source, date_source, target),
            ).rowcount
        _set_zones(con, targets)
        con.commit()
        return count
    finally:
        con.close()


def plan_suggestions(config: Config, targets: list[int]) -> int:
    """Plan each file's own suggestions. A value that is already planned is kept."""
    con = db.connect(config.db_path)
    try:
        count = 0
        for target in set(targets):
            count += con.execute(
                "INSERT INTO planned (file_id, lat, lon, place_from, taken, taken_from, created, place_source, date_source) "
                "SELECT s.file_id, s.lat, s.lon, 'a suggestion: ' || s.place_reason, "
                "s.taken, 'a suggestion: ' || s.date_reason, datetime('now', 'localtime'), s.place_source, s.date_source "
                "FROM suggestions s JOIN files f ON f.id = s.file_id WHERE s.file_id = ? AND f.gone = 0 "
                "ON CONFLICT (file_id) DO UPDATE SET place_from = coalesce(place_from, excluded.place_from), "
                "place_source = iif(lat IS NULL, excluded.place_source, place_source), "
                "date_source = iif(taken IS NULL, excluded.date_source, date_source), "
                "lat = coalesce(lat, excluded.lat), lon = coalesce(lon, excluded.lon), "
                "taken_from = coalesce(taken_from, excluded.taken_from), taken = coalesce(taken, excluded.taken)",
                (target,),
            ).rowcount
        _set_zones(con, targets)
        con.commit()
        return count
    finally:
        con.close()


def _set_zones(con: sqlite3.Connection, targets: list[int]) -> None:
    """Videos store dates in UTC, so a planned date needs a time zone: the place's, or else this computer's."""
    for row in con.execute(
        "SELECT p.file_id, coalesce(p.lat, f.lat) lat, coalesce(p.lon, f.lon) lon FROM planned p JOIN files f ON f.id = p.file_id "
        "WHERE f.kind = 'video' AND p.taken IS NOT NULL AND coalesce(p.zone_from, '') != 'you' "
        "AND p.file_id IN (SELECT value FROM json_each(?))",
        (json.dumps(targets),),
    ).fetchall():
        zone = zones.at(round(row["lat"], 2), round(row["lon"], 2)) if row["lat"] is not None else None
        con.execute("UPDATE planned SET zone = ?, zone_from = ? WHERE file_id = ?",
                    (zone or zones.here(), "place" if zone else "computer", row["file_id"]))  # fmt: skip


def set_zone(config: Config, targets: list[int], zone: str) -> int:
    if not zones.valid(zone):
        raise ValueError("That isn't a known time zone. Pick one from the list, such as America/Los_Angeles.")
    return _update(config, "UPDATE planned SET zone = ?, zone_from = 'you' WHERE taken IS NOT NULL AND file_id = ? "
                           "AND file_id IN (SELECT id FROM files WHERE kind = 'video')", targets, zone)  # fmt: skip


def plan_aside(config: Config, targets: list[int]) -> int:
    """Plan to move duplicates out of the photo folder."""
    return _update(
        config,
        "INSERT INTO planned (file_id, aside, created) SELECT c.file_id, c.original_id, ? FROM copies c JOIN files f ON f.id = c.file_id "
        "WHERE c.file_id = ? AND c.dismissed = 0 AND f.gone = 0 "
        "ON CONFLICT (file_id) DO UPDATE SET aside = excluded.aside",
        targets, str(datetime.now())[:19],
    )  # fmt: skip


def not_a_copy(config: Config, targets: list[int]) -> int:
    """Remember that two photos only look alike."""
    _update(config, "DELETE FROM planned WHERE aside IS NOT ? AND file_id = ? AND file_id IN (SELECT file_id FROM copies WHERE exact = 0)", targets, None)
    count = _update(config, "UPDATE copies SET dismissed = ? WHERE file_id = ? AND exact = 0", targets, 1)
    _update(config, "DELETE FROM issues WHERE code = ? AND file_id = ?", targets, "lookalike")
    return count


def _update(config: Config, statement: str, targets: list[int], value) -> int:
    con = db.connect(config.db_path)
    try:
        count = sum(con.execute(statement, (value, target)).rowcount for target in set(targets))
        con.commit()
        return count
    finally:
        con.close()


def history(config: Config) -> list[dict]:
    con = db.connect(config.db_path)
    try:
        batches = []
        for batch in con.execute("SELECT * FROM batches ORDER BY id DESC LIMIT 100"):
            rows = con.execute("SELECT * FROM applied WHERE batch = ? ORDER BY path", (batch["id"],)).fetchall()
            files = [{"path": r["path"], "state": r["state"], "old": json.loads(r["old"]), "new": json.loads(r["new"])} for r in rows]
            batches.append({"id": batch["id"], "created": batch["created"], "files": files})
        return batches
    finally:
        con.close()


def unplan(config: Config, targets: list[int]) -> int:
    con = db.connect(config.db_path)
    try:
        removed = sum(con.execute("DELETE FROM planned WHERE file_id = ?", (t,)).rowcount for t in set(targets))
        con.commit()
        return removed
    finally:
        con.close()


# Formats a browser can show as they are, for when ffmpeg is missing.
BROWSER = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}


def thumbnail(config: Config, file_id: int, size: int = 400) -> tuple[bytes, str] | None:
    """A JPEG made with ffmpeg. Small ones are cached in the data folder."""
    con = db.connect(config.db_path)
    try:
        row = con.execute("SELECT path, mtime_ns, kind FROM files WHERE id = ? AND gone = 0", (file_id,)).fetchone()
    finally:
        con.close()
    if not row:
        return None
    cached = config.thumbs / f"{file_id}-{row['mtime_ns']}.jpg"
    if size == 400 and cached.is_file():
        return cached.read_bytes(), "image/jpeg"
    source = config.library / row["path"]
    if not shutil.which("ffmpeg"):
        kind = BROWSER.get(source.suffix.lower())
        try:
            return (source.read_bytes(), kind) if kind else None
        except OSError:
            return None
    seek = ["-ss", "1"] if row["kind"] == "video" else []
    for before in (seek, []):  # a clip shorter than a second gives no frame at 1s
        command = ["ffmpeg", "-nostdin", "-v", "error", *before, "-i", str(source), "-frames:v", "1",
                   "-vf", f"scale={size}:{size}:force_original_aspect_ratio=decrease", "-f", "image2pipe",
                   "-c:v", "mjpeg", "-q:v", "5", "-"]  # fmt: skip
        try:
            image = subprocess.run(command, capture_output=True, timeout=30, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        if image:
            if size == 400:
                config.thumbs.mkdir(exist_ok=True)
                cached.write_bytes(image)
            return image, "image/jpeg"
    return None


def make_server(app: App, host: str, port: int, password: str | None = None, tiles: str = TILES) -> ThreadingHTTPServer:
    if host not in LOOPBACK and not password:
        raise ValueError("Set PHOTOTAGGER_PASSWORD before opening the page to your network.")

    # Limits how many images are decoded at once.
    thumb_slots = threading.Semaphore(3)
    tile_site = urlsplit(tiles.replace("{s}.", "*."))
    policy = (
        f"default-src 'self'; img-src 'self' data: {tile_site.scheme}://{tile_site.netloc}; "
        "style-src 'self'; frame-ancestors 'none'"
    )
    static = {
        "/": ("index.html", "text/html"),
        "/app.js": ("app.js", "text/javascript"),
        "/icon.svg": ("icon.svg", "image/svg+xml"),
        "/style.css": ("style.css", "text/css"),
        "/leaflet/leaflet.js": ("leaflet/leaflet.js", "text/javascript"),
        "/leaflet/leaflet.css": ("leaflet/leaflet.css", "text/css"),
    }

    class Handler(BaseHTTPRequestHandler):
        server_version = "PhotoTagger"
        sys_version = ""

        def do_GET(self) -> None:
            if not self._allowed():
                return
            url = urlsplit(self.path)
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            if url.path in static:
                name, kind = static[url.path]
                self._send((STATIC / name).read_bytes(), f"{kind}; charset=utf-8")
            elif url.path == "/api/summary":
                self._json(summary(app, "videos" in query) | {"tiles": tiles, "lens": LENS})
            elif url.path == "/api/folders":
                try:
                    self._json(folders(query.get("path", "")) | {"libraries": app.libraries(), "drives": drives()})
                except (ConfigError, ValueError, OSError) as error:
                    self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            elif url.path == "/api/session":
                self._json(session.about(app.root))
            elif not app.config:
                self.send_error(HTTPStatus.CONFLICT)
            elif url.path == "/api/files":
                page = query.get("page", "0")
                view, code, search, videos, scope, sort = self._view(query)
                self._json(listing(app.config, view, code, search, int(page) if page.isdecimal() else 0, videos, scope, sort))
            elif url.path == "/api/order":
                self._json({"ids": order(app.config, *self._view(query))})
            elif url.path == "/api/collection":
                self._json(collection(app.config, query.get("q", ""), "videos" in query, app.scope))
            elif url.path == "/api/file" and query.get("id", "").isdecimal():
                found = described(app.config, [int(query["id"])])
                self._json({"file": found[0]}) if found else self.send_error(HTTPStatus.NOT_FOUND)
            elif url.path == "/api/around" and query.get("id", "").isdecimal():
                self._json({"around": around(app, int(query["id"]))})
            elif url.path == "/api/day":
                self._json(day(app, query.get("date", "")))
            elif url.path == "/api/metadata" and query.get("id", "").isdecimal():
                with thumb_slots:
                    tags = all_metadata(app.config, int(query["id"]))
                self._json({"tags": tags}) if tags is not None else self.send_error(HTTPStatus.NOT_FOUND)
            elif url.path == "/api/history":
                self._json({"batches": history(app.config)})
            elif url.path == "/api/zones":
                self._json({"zones": zones.names()})
            elif url.path == "/api/places":
                self._json({"places": places(app.config)})
            elif url.path.startswith("/api/thumb/") and url.path[11:].isdecimal():
                with thumb_slots:
                    image = thumbnail(app.config, int(url.path[11:]), 1600 if "large" in query else 400)
                if image:
                    self._send(*image, cache="private, max-age=86400")
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if not self._allowed():
                return
            # Other websites can't send this header, so they can't change anything here.
            if self.headers.get("X-PhotoTagger") != "1":
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            path = urlsplit(self.path).path
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if path == "/api/timeline":
                    if length > LARGEST_EXPORT:
                        raise ValueError("This file is larger than 1 GB, which is too large to read.")
                    self._json({"count": app.import_timeline(self.rfile, length)})
                    return
                body = json.loads(self.rfile.read(min(length, 1_000_000)) or b"{}")
                if path == "/api/library":
                    app.open_library(str(body["path"]))
                    self._json({"library": str(app.config.library)})
                elif path == "/api/quit":
                    if app.writing:
                        raise ConfigError("Photos are being written. Quit when that is done.")
                    self._json({"stopped": True, "aside": app.end_session() if app.shared else None})
                    threading.Thread(target=self.server.shutdown).start()
                elif path == "/api/forget-timeline":
                    app.forget_timeline()
                    self._json({"removed": True})
                elif path == "/api/forget":
                    app.forget(str(body["path"]))
                    self._json({"libraries": app.libraries()})
                elif not app.config:
                    self.send_error(HTTPStatus.CONFLICT)
                elif path == "/api/scan":
                    self._json({"started": app.start_scan(everything=bool(body.get("everything")))})
                elif path == "/api/stop":
                    self._json({"stopping": app.stop_scan()})
                elif path == "/api/candidates":
                    self._json(
                        candidates(
                            app.config, [int(target) for target in body["targets"]], bool(body.get("place")), bool(body.get("date")),
                            str(body.get("sort", "time")), str(body.get("q", "")), max(0, int(body.get("page", 0))),
                        )
                    )  # fmt: skip
                elif path == "/api/details":
                    self._json({"files": described(app.config, [int(each) for each in body["ids"]])})
                elif path == "/api/plan":
                    targets = [int(target) for target in body["targets"]]
                    self._json({"planned": plan(app.config, targets, body.get("place"), body.get("date"))})
                elif path == "/api/plan-phone":
                    self._json(plan_phone(app, [int(target) for target in body["targets"]]))
                elif path == "/api/suggested":
                    self._json({"planned": plan_suggestions(app.config, [int(target) for target in body["targets"]])})
                elif path == "/api/apply":
                    app.start_write("apply", [int(target) for target in body["targets"]])
                    self._json({"started": True}, HTTPStatus.ACCEPTED)
                elif path == "/api/undo":
                    app.start_write("undo", int(body["batch"]))
                    self._json({"started": True}, HTTPStatus.ACCEPTED)
                elif path == "/api/zone":
                    self._json({"changed": set_zone(app.config, [int(target) for target in body["targets"]], str(body["zone"]))})
                elif path == "/api/aside":
                    self._json({"planned": plan_aside(app.config, [int(target) for target in body["targets"]])})
                elif path == "/api/not-a-copy":
                    self._json({"changed": not_a_copy(app.config, [int(target) for target in body["targets"]])})
                elif path == "/api/unplan":
                    self._json({"removed": unplan(app.config, [int(target) for target in body["targets"]])})
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            except (ConfigError, ValueError, OSError) as error:
                self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            except (KeyError, TypeError, AttributeError):
                self._json({"error": "The page sent something unexpected."}, HTTPStatus.BAD_REQUEST)

        def _view(self, query: dict[str, str]) -> tuple[str, str, str, bool, str, str]:
            view = query.get("view") if query.get("view") in ("existing", "planned", "all") else "new"
            sort = query.get("sort") if query.get("sort") in ORDERS else "folder"
            return view, query.get("issue", ""), query.get("q", ""), "videos" in query, app.scope, sort

        def _allowed(self) -> bool:
            if password:
                sent = self.headers.get("Authorization", "")
                try:
                    given = base64.b64decode(sent.removeprefix("Basic ")).partition(b":")[2]
                except ValueError:
                    given = b""
                if hmac.compare_digest(given, password.encode()):
                    return True
                self.send_response(HTTPStatus.UNAUTHORIZED)
                self.send_header("WWW-Authenticate", 'Basic realm="PhotoTagger", charset="UTF-8"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            # Without a password, only answer to local names (blocks DNS rebinding).
            name = urlsplit(f"//{self.headers.get('Host', '')}").hostname
            if name in LOOPBACK:
                return True
            self.send_error(HTTPStatus.FORBIDDEN)
            return False

        def _json(self, value: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
            self._send(json.dumps(value).encode(), "application/json", status=status)

        def _send(self, body: bytes, kind: str, cache: str = "no-store", status: HTTPStatus = HTTPStatus.OK) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", policy)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the browser moved on

        def log_message(self, *args) -> None:
            pass

    return ThreadingHTTPServer((host, port), Handler)
