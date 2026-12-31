"""The running app: which library is open, and its background scans."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

from . import apply, db, rules, scan, session, timeline
from .config import Config, ConfigError


class App:
    def __init__(self, data: str, library: str | None = None, settle_seconds: int = 60):
        self.root = Path(data).expanduser().resolve()
        self.settle_seconds = settle_seconds
        self.config: Config | None = None
        self.scope = ""  # when set, only this folder inside the library is shown
        self.scanning = False
        self.scan_progress = {"step": "finding", "done": 0, "total": 0}
        self.stopped = False  # by the user. Automatic scans then wait until the user scans again.
        self._stop = threading.Event()
        self._reading_since = 0.0
        self.writing = False
        self.written = 0
        self.outcome: dict | None = None  # of the last apply or undo
        self.error: str | None = None
        self.shared: Path | None = None  # the folder the portable version runs from
        self._lock = threading.Lock()
        chosen = library or self._remembered()
        if chosen:
            try:
                self._open(chosen)
            except ConfigError as error:
                if library:
                    raise
                self.error = str(error)  # e.g. an unplugged drive: let the user choose again

    @property
    def _settings(self) -> Path:
        return self.root / "settings.json"

    def _remembered(self) -> str | None:
        try:
            return json.loads(self._settings.read_text())["library"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def open_library(self, path: str) -> None:
        """Switch to a folder, remember it, and scan it."""
        with self._lock:
            if self.scanning or self.writing:
                raise ConfigError("A scan or write is running. Try again when it finishes.")
            self._open(path)
            self.error, self.stopped = None, False
            self._settings.write_text(json.dumps({"library": str(self.config.library / self.scope)}))
        self.start_scan()

    def _open(self, path: str) -> None:
        """Open a folder. If it is inside a scanned one, open that and show only this part, so suggestions can use the rest."""
        folder = Path(path).expanduser().resolve()
        if folder.is_dir():
            known = self.libraries()
            own = next((each for each in known if each["path"] == str(folder)), None)
            outer = [each["path"] for each in known if each["complete"] and Path(each["path"]) in folder.parents and Path(each["path"]).is_dir()]
            if outer and not (own and (own["planned"] or own["undo"])):
                library = min(outer, key=len)
                self.config = Config.create(library, str(self.root), self.settle_seconds)
                self.scope = folder.relative_to(library).as_posix()
                return
        self.config, self.scope = Config.create(path, str(self.root), self.settle_seconds), ""

    def libraries(self) -> list[dict]:
        """Every folder scanned so far, with what would be lost by forgetting it."""
        found = []
        for path in [self.root / "phototagger.db", *sorted(self.root.glob("libraries/*/phototagger.db"))]:
            if not path.is_file():
                continue
            con = db.connect(path)
            try:
                library = db.get_state(con, "library")
                if library:
                    count = lambda query: con.execute(query).fetchone()[0]  # noqa: E731
                    found.append({
                        "path": library, "data": str(path.parent),
                        "current": bool(self.config and str(self.config.library) == library),
                        "complete": db.get_state(con, "baseline") is not None,
                        "files": count("SELECT count(*) FROM files WHERE gone = 0"),
                        "planned": count("SELECT count(*) FROM planned JOIN files ON id = file_id WHERE gone = 0"),
                        "undo": count("SELECT count(*) FROM applied WHERE state = 'done'"),
                    })  # fmt: skip
            finally:
                con.close()
        return found

    def end_session(self) -> str | None:
        """For the portable version: clear everything it knows. Returns where copies that were moved out are now."""
        if self.stop_scan():
            for _ in range(600):
                if not self.scanning:
                    break
                time.sleep(0.1)
        with self._lock:
            if self.scanning or self.writing:
                raise ConfigError("A scan or write is running. Quit when it finishes.")
            try:
                saved = session.end(self.root, self.shared)
            except session.Unfinished as error:
                raise ConfigError(str(error)) from error
            self.config, self.scope = None, ""
            return saved

    def forget(self, library: str) -> None:
        """Delete the records and previews of one folder. Never touches photos, and keeps untouched copies."""
        with self._lock:
            if self.scanning or self.writing:
                raise ConfigError("A scan or write is running. Try again when it finishes.")
            entry = next((each for each in self.libraries() if each["path"] == library), None)
            if not entry:
                raise ConfigError("That folder has no records.")
            data = Path(entry["data"])
            if (data / "originals").is_dir():
                # Batch numbers start again at 1, so old copies must not stay in the way.
                (data / "originals").rename(data / f"originals-kept-{time.strftime('%Y%m%d-%H%M%S')}")
            if entry["current"]:
                self.config, self.scope = None, ""
                self._settings.unlink(missing_ok=True)
            shutil.rmtree(data / "thumbs", ignore_errors=True)
            for name in ("phototagger.db-wal", "phototagger.db-shm", "phototagger.db"):
                (data / name).unlink(missing_ok=True)

    def import_timeline(self, source, length: int) -> int:
        """Read a Google Timeline export sent by the page, then renew the suggestions."""
        with self._lock:
            if self.scanning or self.writing:
                raise ConfigError("A scan or write is running. Try again when it finishes.")
            self.scanning = True
            self._progress("timeline", 0, 0)
        upload = self.root / "timeline-upload.json"
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with open(upload, "wb", opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
                while length > 0 and (part := source.read(min(length, 1 << 20))):
                    handle.write(part)
                    length -= len(part)
            if length:
                raise ConfigError("The file didn't arrive completely. Try again.")
            count = timeline.load(upload, self.root / "timeline.db")
            self._renew()
            return count
        finally:
            upload.unlink(missing_ok=True)
            self.scanning = False

    def forget_timeline(self) -> None:
        with self._lock:
            if self.scanning or self.writing:
                raise ConfigError("A scan or write is running. Try again when it finishes.")
            (self.root / "timeline.db").unlink(missing_ok=True)
            self._renew()

    def _renew(self) -> None:
        """Rebuild the suggestions of the open library. Others follow at their next scan."""
        if not self.config or not self._scanned_before():
            return
        con = db.connect(self.config.db_path)
        try:
            rules.refresh(con)
            con.commit()
        finally:
            con.close()

    def start_scan(self, everything: bool = False, automatic: bool = False) -> bool:
        with self._lock:
            if self.scanning or self.writing or not self.config:
                return False
            # A first scan covers a whole folder, so it starts only when the user has seen which one.
            if automatic and (self.stopped or not self._scanned_before()):
                return False
            self.scanning, self.stopped, self.error = True, False, None
            self._stop.clear()
            self._progress("finding", 0, 0)
            config, scope = self.config, self.scope
        threading.Thread(target=self._scan, args=(config, everything, scope), daemon=True).start()
        return True

    def _scanned_before(self) -> bool:
        con = db.connect(self.config.db_path)
        try:
            return db.get_state(con, "baseline") is not None
        finally:
            con.close()

    def stop_scan(self) -> bool:
        """Ask the scan to stop. It finishes the files it is reading first."""
        with self._lock:
            if self.scanning:
                self._stop.set()
            return self.scanning

    @property
    def stopping(self) -> bool:
        return self.scanning and self._stop.is_set()

    def _scan(self, config: Config, everything: bool, scope: str) -> None:
        try:
            result = scan.scan(config, self._progress, self._stop.is_set, everything, scope)
            self.stopped = result.stopped
        except Exception as error:  # shown on the page instead of dying silently
            self.error = str(error)
        finally:
            self.scanning = False

    def _progress(self, step: str, done: int, total: int) -> None:
        if step == "reading" and done == 0:
            self._reading_since = time.monotonic()
        self.scan_progress = {"step": step, "done": done, "total": total}
        if step == "reading" and done:
            each = (time.monotonic() - self._reading_since) / done
            self.scan_progress["secondsLeft"] = round(each * (total - done))

    def start_write(self, action: str, argument) -> None:
        """Run "apply" with file ids, or "undo" with a batch number, in the background."""
        with self._lock:
            if self.scanning or self.writing:
                raise ConfigError("A scan or write is running. Try again when it finishes.")
            self.writing, self.written, self.outcome = True, 0, None
            config = self.config

        def progress(done: int) -> None:
            self.written = done

        def run() -> None:
            try:
                self.outcome = {"apply": apply.apply, "undo": apply.undo}[action](config, argument, progress)
            except Exception as error:
                self.outcome = {"action": action, "written": 0, "skipped": [], "error": str(error)}
            finally:
                self.writing = False

        # Not a daemon thread: stopping the app waits for the write to finish.
        threading.Thread(target=run).start()

    def repeat(self, minutes: int) -> None:
        def loop() -> None:
            while True:
                self.start_scan(automatic=True)
                time.sleep(minutes * 60)

        threading.Thread(target=loop, daemon=True).start()


def drives() -> list[dict]:
    """Places worth a button in the folder picker: Pictures, mounted shares and connected drives."""
    found, user = [Path.home() / "Pictures", Path.home()], Path.home().name
    for parent in (Path("/mnt"), Path("/run/media") / user, Path("/media") / user):
        try:
            found += sorted(each for each in parent.iterdir() if each.is_dir())
        except OSError:
            pass
    return [{"path": str(each), "name": "Home" if each == Path.home() else each.name} for each in found if each.is_dir()]


def folders(path: str) -> dict:
    """Names of the folders inside a folder, for the folder picker."""
    here = Path(path or "~").expanduser().resolve()
    if not here.is_dir():
        raise ConfigError(f"Folder not found: {here}")
    names = []
    try:
        with os.scandir(here) as entries:
            for entry in entries:
                if not entry.name.startswith(".") and entry.is_dir():
                    names.append(entry.name)
    except OSError as error:
        raise ConfigError(f"Can't open {here}: {error.strerror}") from error
    return {
        "path": str(here),
        "parent": None if here.parent == here else str(here.parent),
        "folders": sorted(names, key=str.casefold),
    }
