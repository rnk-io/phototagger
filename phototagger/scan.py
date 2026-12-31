"""Walk the library and keep the database in step with it. Files are only ever opened for reading."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import copies, db, metadata, rules
from .config import Config

PHOTOS = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff", ".webp", ".dng", ".gif", ".bmp"}
VIDEOS = {".mp4", ".mov", ".m4v", ".3gp", ".avi", ".mpg", ".mpeg", ".mkv", ".wmv"}
BATCH = 200
EDGE = 64 * 1024


class ScanError(Exception):
    pass


@dataclass
class Result:
    checked: int = 0
    added: int = 0
    moved: int = 0
    changed: int = 0
    gone: int = 0
    still_copying: int = 0
    problems: int = 0
    first_scan: bool = False
    stopped: bool = False


@dataclass
class Found:
    path: str
    full: Path
    size: int
    mtime_ns: int


def fingerprint(path: Path, size: int) -> str:
    """Identify content from its size, start and end, so large videos stay quick."""
    digest = hashlib.sha256(str(size).encode())
    with open(path, "rb") as handle:
        digest.update(handle.read(EDGE))
        if size > EDGE:
            handle.seek(max(EDGE, size - EDGE))
            digest.update(handle.read(EDGE))
    return digest.hexdigest()


def walk(config: Config, settle: bool, result: Result, scope: str = "") -> Iterator[Found]:
    def problem(_: OSError) -> None:
        result.problems += 1

    for folder, subfolders, names in os.walk(config.library / scope, onerror=problem):
        # Dot folders hold trash, Syncthing versions and app data, not photos.
        subfolders[:] = sorted(name for name in subfolders if not name.startswith("."))
        for name in sorted(names):
            if name.startswith((".", "~syncthing~")):
                continue
            if os.path.splitext(name)[1].lower() not in PHOTOS | VIDEOS:
                continue
            full = Path(folder, name)
            path = full.relative_to(config.library).as_posix()
            try:
                path.encode("utf-8")
                info = full.lstat()
            except (OSError, UnicodeEncodeError):
                result.problems += 1
                continue
            if "\n" in path or "\r" in path:
                result.problems += 1
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if settle and time.time() - info.st_ctime < config.settle_seconds:
                result.still_copying += 1
                continue
            yield Found(path, full, info.st_size, info.st_mtime_ns)


def scan(
    config: Config,
    progress: Callable[[str, int, int], None] = lambda step, done, total: None,
    stopping: Callable[[], bool] = lambda: False,
    everything: bool = False,
    scope: str = "",
) -> Result:
    """Read new and changed files, or every file with `everything`. Work done before a stop is kept.

    With `scope`, only that folder inside the library is looked at. The rest keeps its records.

    `progress` gets the step ("finding", "reading", "comparing" or "finishing"), files done, and the total (0 if unknown).
    """
    con = db.connect(config.db_path)
    try:
        return _scan(con, config, progress, stopping, everything, scope)
    finally:
        con.close()


def _scan(con: sqlite3.Connection, config: Config, progress, stopping, everything: bool, scope: str) -> Result:
    library = db.get_state(con, "library")
    if library and library != str(config.library):
        raise ScanError(f"This database belongs to {library}. Use a separate data folder.")
    # Until one full scan finishes, everything found counts as already there. This also covers a stopped first scan.
    first = db.get_state(con, "baseline") is None
    result = Result(first_scan=first)
    status = "existing" if first else "new"

    found = []
    progress("finding", 0, 0)
    for item in walk(config, settle=not first, result=result, scope=scope):
        if stopping():
            result.stopped = True
            return result  # nothing is stored yet
        found.append(item)
        if len(found) % BATCH == 0:
            progress("finding", len(found), 0)
    known, elsewhere = {}, {}
    for row in con.execute("SELECT * FROM files"):
        if not scope or row["path"].startswith(f"{scope}/"):
            known[row["path"]] = row
        else:
            elsewhere.setdefault(row["fingerprint"], []).append(row)
    if not found and not result.still_copying:
        # An unmounted drive looks like an empty folder. Changing nothing is the safe answer.
        raise ScanError("No photos found. Is the drive connected?")

    db.set_state(con, "library", str(config.library))
    pending = []
    for item in found:
        row = known.get(item.path)
        if not everything and row and row["size"] == item.size and row["mtime_ns"] == item.mtime_ns:
            if row["gone"]:
                con.execute("UPDATE files SET gone = 0 WHERE id = ?", (row["id"],))
            result.checked += 1
        else:
            pending.append(item)
    con.commit()
    progress("reading", 0, len(pending))

    seen = {item.path for item in found}
    # Paths that vanished are candidates for having been moved.
    vanished: dict[str, list[sqlite3.Row]] = {}
    for path, row in known.items():
        if path not in seen and not (config.library / path).exists():
            vanished.setdefault(row["fingerprint"], []).append(row)

    for start in range(0, len(pending), BATCH):
        if stopping():
            result.stopped = True
            break
        batch = []
        for item in pending[start : start + BATCH]:
            try:
                batch.append((item, fingerprint(item.full, item.size)))
            except OSError:
                result.problems += 1
        read = metadata.read_batch([item.full for item, _ in batch]) if batch else {}
        for item, print_ in batch:
            meta = read.get(str(item.full))
            if meta is None:  # deleted while we were reading
                result.problems += 1
                continue
            # A file that came from outside the scanned folder keeps its history too.
            if item.path not in known and print_ in elsewhere and print_ not in vanished:
                vanished[print_] = [row for row in elsewhere.pop(print_) if not (config.library / row["path"]).exists()]
            _store(con, item, print_, meta, known, vanished, status, result)
            result.checked += 1
        con.commit()
        progress("reading", min(start + BATCH, len(pending)), len(pending))

    progress("finishing", 0, 0)
    if result.stopped:
        rules.refresh(con)
        con.commit()
        return result

    # An unreadable folder would make its files look deleted, so skip this then.
    if not result.problems:
        for rows in vanished.values():
            for row in rows:
                if not row["gone"]:
                    con.execute("UPDATE files SET gone = 1 WHERE id = ?", (row["id"],))
                    result.gone += 1

    if not first and not copies.find(con, config, progress, stopping):
        result.stopped = True
        rules.refresh(con)
        con.commit()
        return result

    rules.refresh(con)
    if first:
        db.set_state(con, "baseline", _now())
    db.set_state(con, "last_scan", _now())
    db.set_state(con, "last_result", json.dumps(result.__dict__))
    con.commit()
    return result


def _store(con, item, print_, meta, known, vanished, status, result) -> None:
    folder = item.path.rpartition("/")[0]
    kind = "video" if item.full.suffix.lower() in VIDEOS else "photo"
    values = {
        "path": item.path, "folder": folder, "size": item.size, "mtime_ns": item.mtime_ns,
        "fingerprint": print_, "kind": kind, "camera": meta.camera,
        "taken": meta.taken.isoformat(" ", "seconds") if meta.taken else None,
        "lat": meta.lat, "lon": meta.lon, "place_trust": meta.place_trust,
        "meta_issues": json.dumps(meta.issues),
    }  # fmt: skip
    row = known.get(item.path)
    if row:
        result.changed += (row["size"], row["mtime_ns"]) != (item.size, item.mtime_ns)
    elif vanished.get(print_):
        row = vanished[print_].pop()
        result.moved += 1
    if row:
        # Status is left alone: an edited or moved photo keeps its history.
        assignments = ", ".join(f"{name} = :{name}" for name in values)
        con.execute(f"UPDATE files SET {assignments}, gone = 0 WHERE id = :id", {**values, "id": row["id"]})
        return
    values |= {"status": status, "first_seen": _now()}
    names = ", ".join(values)
    marks = ", ".join(f":{name}" for name in values)
    con.execute(f"INSERT INTO files ({names}) VALUES ({marks})", values)
    result.added += 1


def _now() -> str:
    return datetime.now().isoformat(" ", "seconds")
