"""Find chat-app copies of photos that are already in the library.

Chat apps shrink a photo and strip its metadata, but don't crop it. So both are scaled to a tiny grey picture and
compared. Only new files are checked, and only against photos taken shortly before the copy was sent.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from . import names
from .config import Config

SIDE = 48
BEFORE, AFTER = timedelta(days=31), timedelta(days=2)
SAME = 4.0  # average difference per pixel, out of 255
FLAT = 6.0  # pictures with less contrast than this all look alike
WORKERS = 4


def find(con: sqlite3.Connection, config: Config, progress: Callable[[str, int, int], None], stopping: Callable[[], bool]) -> bool:
    """Compare new chat photos that haven't been compared yet. Returns False when stopped."""
    if not shutil.which("ffmpeg"):
        return True
    waiting = []
    for row in con.execute(
        "SELECT * FROM files WHERE gone = 0 AND status = 'new' AND kind = 'photo' "
        # A photo that arrived after its copy counts too, so compare again when there are newer files.
        "AND NOT EXISTS (SELECT 1 FROM compared c WHERE c.file_id = id AND c.mtime_ns = files.mtime_ns "
        "AND c.newest = (SELECT max(id) FROM files))"
    ).fetchall():
        if found := names.sent(row["path"].rsplit("/", 1)[-1]):
            waiting.append((row, found[0]))
    for number, (row, sent) in enumerate(waiting):
        if stopping():
            return False
        progress("comparing", number, len(waiting))
        _compare(con, config, row, sent)
        con.commit()
    return True


def _compare(con: sqlite3.Connection, config: Config, row: sqlite3.Row, sent) -> None:
    originals = [
        other
        for other in con.execute(
            "SELECT * FROM files WHERE gone = 0 AND kind = 'photo' AND id != ? AND size > ? AND taken >= ? AND taken < ?",
            (row["id"], row["size"], str(sent - BEFORE), str(sent + AFTER)),
        )
        if not names.sent(other["path"].rsplit("/", 1)[-1])
    ]
    looks = _looks(con, config, [row, *originals])
    mine = looks.get(row["id"])
    best = None
    if mine:
        for other in originals:
            theirs = looks.get(other["id"])
            if theirs:
                apart = difference(mine, theirs)
                if apart <= SAME and (best is None or apart < best[0]):
                    best = apart, other["id"]
    if best and con.execute("SELECT 1 FROM copies WHERE file_id = ? AND original_id = ? AND dismissed = 1", (row["id"], best[1])).fetchone():
        pass  # the user has said these only look alike
    else:
        con.execute("DELETE FROM copies WHERE file_id = ?", (row["id"],))
    if best:
        con.execute("INSERT OR IGNORE INTO copies (file_id, original_id, exact) VALUES (?, ?, 0)", (row["id"], best[1]))
    con.execute("INSERT OR REPLACE INTO compared VALUES (?, ?, (SELECT max(id) FROM files))", (row["id"], row["mtime_ns"]))


def _looks(con: sqlite3.Connection, config: Config, rows: list[sqlite3.Row]) -> dict[int, bytes | None]:
    """The tiny pictures, from the database or made now."""
    found, missing = {}, []
    for row in rows:
        known = con.execute("SELECT grey FROM looks WHERE file_id = ? AND mtime_ns = ?", (row["id"], row["mtime_ns"])).fetchone()
        if known:
            found[row["id"]] = known["grey"]
        else:
            missing.append(row)
    with ThreadPoolExecutor(WORKERS) as pool:
        for row, grey in zip(missing, pool.map(lambda row: shrink(config.library / row["path"]), missing)):
            found[row["id"]] = grey
            con.execute("INSERT OR REPLACE INTO looks VALUES (?, ?, ?)", (row["id"], row["mtime_ns"], grey))
    return found


def shrink(path: Path) -> bytes | None:
    """A tiny grey version with even brightness and contrast, or None if there's nothing to go by."""
    command = ["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", str(path), "-frames:v", "1",
               "-vf", f"scale={SIDE}:{SIDE}:flags=area,format=gray", "-f", "rawvideo", "-"]  # fmt: skip
    try:
        grey = subprocess.run(command, capture_output=True, timeout=60, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    if len(grey) != SIDE * SIDE:
        return None
    mean = sum(grey) / len(grey)
    spread = (sum((value - mean) ** 2 for value in grey) / len(grey)) ** 0.5
    if spread < FLAT:
        return None
    return bytes(max(0, min(255, round(128 + (value - mean) * 48 / spread))) for value in grey)


def difference(one: bytes, two: bytes) -> float:
    # A quick look at every 16th pixel settles most pairs.
    rough = sum(abs(a - b) for a, b in zip(one[::16], two[::16])) / len(one[::16])
    if rough > 3 * SAME:
        return rough
    return sum(abs(a - b) for a, b in zip(one, two)) / len(one)
