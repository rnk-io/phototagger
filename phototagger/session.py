"""The portable version keeps everything for one session only: scans, plans, undo and location history.

It is all in one folder on the computer in use, never in the shared folder. Quit deletes it. After a crash or a
power cut it is still there, so the next start on that computer carries on and nothing that was applied loses its undo.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path

from . import apply, db
from .config import Config


class Unfinished(Exception):
    """Something would be lost, so the session has to stay."""


def folder() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return state / "phototagger-session"


def start() -> Path:
    here = folder()
    here.mkdir(parents=True, exist_ok=True)
    here.chmod(0o700)
    return here


def _records(data: Path) -> list[Path]:
    return [path for path in (data / "phototagger.db", *sorted(data.glob("libraries/*/phototagger.db"))) if path.is_file()]


def about(data: Path) -> dict:
    """What ending the session would drop."""
    found = {"planned": 0, "undo": 0, "aside": 0}
    for path in _records(data):
        con = db.connect(path)
        try:
            found["planned"] += con.execute("SELECT count(*) FROM planned JOIN files ON id = file_id WHERE gone = 0").fetchone()[0]
            found["undo"] += con.execute("SELECT count(*) FROM applied WHERE state = 'done'").fetchone()[0]
            found["aside"] += len(_aside(con))
        finally:
            con.close()
    return found


def _aside(con) -> list:
    return con.execute("SELECT * FROM applied WHERE state = 'done' AND json_extract(new, '$.aside') IS NOT NULL").fetchall()


def end(data: Path, shared: Path) -> str | None:
    """Delete the session. Copies that were moved out of the photos exist only here, so those are saved first.

    Returns the folder they are in now, if there are any.
    """
    saved = None
    for path in _records(data):
        con = db.connect(path)
        try:
            library = db.get_state(con, "library")
            if library:
                apply.recover(con, Config(Path(library), path.parent))
            if con.execute("SELECT 1 FROM applied WHERE state = 'writing'").fetchone():
                raise Unfinished(f"A change to a photo in {library} was interrupted, and that folder can't be reached now. Connect it and try again.")
            if rows := _aside(con):
                saved = saved or _new_folder(shared)
                for row in rows:
                    _save(path.parent / row["original"], saved / Path(library).name / row["path"], row["before_sha"])
        except OSError as error:
            raise Unfinished(f"The copies you moved out couldn't be saved ({error.strerror}), so nothing was cleared.") from error
        finally:
            con.close()
    for _ in range(5):  # a last preview may still be on its way in
        shutil.rmtree(data, ignore_errors=True)
        if not data.exists():
            return str(saved) if saved else None
        time.sleep(0.2)
    raise Unfinished(f"Some of the session's files couldn't be deleted. They are in {data}.")


def _new_folder(shared: Path) -> Path:
    """In the shared folder, or in the home folder when that one can't be written."""
    name = time.strftime("%Y-%m-%d %H-%M-%S")
    for parent in (shared / "Set aside", Path.home() / "PhotoTagger set aside"):
        try:
            (parent / name).mkdir(parents=True)
            return parent / name
        except OSError as error:
            problem = error
    raise problem


def _save(source: Path, target: Path, sha: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    while target.exists():  # two folders with the same name
        target = target.with_name(f"other {target.name}")
    shutil.copyfile(source, target)
    with open(target, "rb+") as handle:
        os.fsync(handle.fileno())
        if hashlib.file_digest(handle, "sha256").hexdigest() != sha:
            raise Unfinished(f"{source} couldn't be saved correctly, so nothing was cleared.")
