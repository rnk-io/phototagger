"""Write planned changes into files, and undo them.

This is the only module that touches the photo library. For each file it:
  1. checks that the file is unchanged since the scan,
  2. keeps an untouched copy in the data folder,
  3. edits a second copy there and checks the result, including that the picture itself is identical,
  4. swaps the checked copy into place in one step.
Formats that exiftool can't write get an .xmp file beside them, and the file itself is never opened for writing.
A duplicate is moved to the data folder instead, once the photo it copies is confirmed to be there.
A file that fails any check is left as it was, and its plan is kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import struct
import subprocess
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from . import db, metadata, rules, scan, zones
from .config import Config

PHOTOS = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff", ".webp", ".dng"}
VIDEOS = {".mp4", ".mov", ".m4v", ".3gp"}
HEADROOM = 200 * 1024 * 1024


# Entries that point to an embedded preview. When the preview is gone, exiftool refuses to write.
PREVIEW = {"Compression", "OtherImage", "OtherImageStart", "OtherImageLength", "ThumbnailImage", "ThumbnailOffset",
           "ThumbnailLength", "PreviewImage", "PreviewImageStart", "PreviewImageLength"}  # fmt: skip


class Skip(Exception):
    """This file can't be changed safely. The message is shown to the user."""


class Damaged(Skip):
    """exiftool can read the metadata, but not all it points to."""


def apply(config: Config, targets: list[int], progress: Callable[[int], None] = lambda done: None) -> dict:
    con = db.connect(config.db_path)
    try:
        recover(con, config)
        marks = ",".join("?" * len(targets))
        rows = con.execute(
            "SELECT f.*, p.lat plan_lat, p.lon plan_lon, p.place_from, p.taken plan_taken, p.taken_from, p.place_source, p.date_source, "
            "p.zone, p.zone_from, p.aside "
            f"FROM files f JOIN planned p ON p.file_id = f.id WHERE f.gone = 0 AND f.id IN ({marks}) ORDER BY f.path",
            targets,
        ).fetchall()
        _check_space(config, rows)
        batch = con.execute("INSERT INTO batches (created) VALUES (?)", (scan._now(),)).lastrowid
        con.commit()
        written, skipped = 0, []
        for number, row in enumerate(rows, 1):
            try:
                (_aside_one if row["aside"] else _apply_one)(con, config, batch, row)
                written += 1
            except (Skip, OSError, RuntimeError) as error:
                con.rollback()
                skipped.append({"path": row["path"], "reason": str(error)})
            progress(number)
        if written:
            rules.refresh(con)
        else:
            con.execute("DELETE FROM batches WHERE id = ?", (batch,))
        con.commit()
        return {"action": "apply", "written": written, "skipped": skipped}
    finally:
        con.close()


def _check_space(config: Config, rows: list[sqlite3.Row]) -> None:
    sizes = [row["size"] for row in rows]
    if not sizes:
        raise Skip("Nothing to apply.")
    if shutil.disk_usage(config.data).free < sum(sizes) + max(sizes) + HEADROOM:
        raise Skip("There isn't enough free disk space to keep untouched copies.")
    if shutil.disk_usage(config.library).free < max(sizes) + HEADROOM:
        raise Skip("There isn't enough free disk space in the photo folder.")


def _apply_one(con: sqlite3.Connection, config: Config, batch: int, row: sqlite3.Row) -> None:
    target = config.library / row["path"]
    suffix = target.suffix.lower()
    if suffix not in PHOTOS | VIDEOS | metadata.SIDECAR:
        raise Skip(f"Writing to {suffix[1:].upper()} files isn't supported.")
    place = (row["plan_lat"], row["plan_lon"]) if row["plan_lat"] is not None else None
    taken = datetime.fromisoformat(row["plan_taken"]) if row["plan_taken"] else None
    zone = row["zone"] if taken and row["kind"] == "video" else None
    if taken and row["kind"] == "video" and not zone:
        raise Skip("Choose a time zone for this video's date first.")
    if suffix in metadata.SIDECAR:
        return _apply_sidecar(con, config, batch, row, target, place, taken, zone)
    _check_unchanged(target, row)

    originals = config.data / "originals" / str(batch)
    originals.mkdir(parents=True, exist_ok=True)
    original = originals / f"{row['id']}{suffix}"
    edited = originals / f"{row['id']}.edited{suffix}"
    try:
        shutil.copyfile(target, original)
        _sync(original)
        before = _sha(original)
        if before != _sha(target):
            raise Skip("The file changed while it was being copied. Scan and try again.")
        shutil.copyfile(original, edited)
        try:
            _write(edited, original, suffix in VIDEOS, place, taken, zone)
        except Damaged:
            if suffix not in (".jpg", ".jpeg"):
                raise
            shutil.copyfile(original, edited)
            _drop_lost_previews(edited, original)
            _write(edited, original, False, place, taken, zone)
        meta = _verify(original, edited, place, taken)
        after = _sha(edited)

        # Recorded first, so a crash during the swap can be sorted out at the next start.
        old, new = _values(row, place, taken, zone)
        con.execute(
            "INSERT INTO applied (batch, file_id, path, original, before_sha, after_sha, old, new, state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'writing')",
            (batch, row["id"], row["path"], str(original.relative_to(config.data)), before, after,
             json.dumps(old), json.dumps(new)),
        )  # fmt: skip
        con.commit()
        try:
            _check_unchanged(target, row)
            _swap(edited, target)
        except BaseException:
            con.execute("DELETE FROM applied WHERE batch = ? AND file_id = ? AND state = 'writing'", (batch, row["id"]))
            con.commit()
            raise
    except BaseException:
        original.unlink(missing_ok=True)
        raise
    finally:
        edited.unlink(missing_ok=True)

    con.execute("UPDATE applied SET state = 'done' WHERE batch = ? AND file_id = ?", (batch, row["id"]))
    _store(con, row["id"], target, meta)
    con.execute("DELETE FROM planned WHERE file_id = ?", (row["id"],))
    con.commit()


def _values(row: sqlite3.Row, place, taken: datetime | None, zone: str | None) -> tuple[dict, dict]:
    """The old and new values, as kept in the history."""
    old = {"lat": row["lat"], "lon": row["lon"], "taken": row["taken"]}
    new = {"lat": place and place[0], "lon": place and place[1], "place_from": row["place_from"] if place else None,
           "taken": taken and str(taken), "taken_from": row["taken_from"] if taken else None,
           "place_source": row["place_source"] if place else None, "date_source": row["date_source"] if taken else None,
           "zone": zone, "zone_from": row["zone_from"] if zone else None}  # fmt: skip
    return old, new


def _apply_sidecar(con: sqlite3.Connection, config: Config, batch: int, row: sqlite3.Row, target: Path, place, taken, zone) -> None:
    """Write the values to an .xmp file beside the target, keeping what an existing one already holds."""
    _check_unchanged(target, row)
    beside = metadata.sidecar(target)
    if beside.is_symlink() or (beside.exists() and not beside.is_file()):
        raise Skip(f"{beside.name} is not a normal file, so it was left alone.")
    originals = config.data / "originals" / str(batch)
    originals.mkdir(parents=True, exist_ok=True)
    original, edited = originals / f"{row['id']}.xmp", originals / f"{row['id']}.edited.xmp"
    before = ""  # there was no .xmp file, so undo removes the new one
    try:
        if beside.is_file():
            shutil.copyfile(beside, original)
            _sync(original)
            before = _sha(original)
            shutil.copyfile(original, edited)
        _write_sidecar(edited, original, place, taken, zone)
        meta = metadata.read_batch([edited])[str(edited)]
        _check_values(meta, place, taken)
        after = _sha(edited)
        old, new = _values(row, place, taken, zone)
        con.execute(
            "INSERT INTO applied (batch, file_id, path, original, before_sha, after_sha, old, new, state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'writing')",
            (batch, row["id"], row["path"], str(original.relative_to(config.data)), before, after,
             json.dumps(old), json.dumps(new | {"sidecar": True})),
        )  # fmt: skip
        con.commit()
        try:
            _check_unchanged(target, row)
            if before:
                if _sha(beside) != before:
                    raise Skip(f"{beside.name} changed while it was being edited. Try again.")
                _swap(edited, beside)
            else:
                _create(edited, beside)
        except BaseException:
            con.execute("DELETE FROM applied WHERE batch = ? AND file_id = ? AND state = 'writing'", (batch, row["id"]))
            con.commit()
            raise
    except BaseException:
        original.unlink(missing_ok=True)
        raise
    finally:
        edited.unlink(missing_ok=True)
    con.execute("UPDATE applied SET state = 'done' WHERE batch = ? AND file_id = ?", (batch, row["id"]))
    _store(con, row["id"], target, metadata.read_batch([target])[str(target)])
    con.execute("DELETE FROM planned WHERE file_id = ?", (row["id"],))
    con.commit()


def _write_sidecar(edited: Path, original: Path, place, taken: datetime | None, zone: str | None) -> None:
    lines = []
    if place:
        lines += ["-XMP-exif:GPSAltitude=", f"-XMP-exif:GPSLatitude={place[0]:.7f}", f"-XMP-exif:GPSLongitude={place[1]:.7f}"]
    if taken:
        offset = f"{zones.aware(taken, zone):%z}" if zone else ""
        lines += [f"-XMP-exif:DateTimeOriginal={taken:%Y:%m:%d %H:%M:%S}{offset and f'{offset[:3]}:{offset[3:5]}'}",
                  "-XMP-photoshop:DateCreated=", "-XMP-xmp:CreateDate="]  # fmt: skip
    lines += _tags(original, bool(place), taken is not None) if original.is_file() else _tag_lines([], bool(place), taken is not None)
    how = ["-overwrite_original"] if edited.is_file() else ["-o"]  # without a source file, -o makes a new one
    _exiftool(lines, [*how, str(edited)])


def _create(source: Path, target: Path) -> None:
    """Put a copy of source at target in one step, and never over a file that is already there."""
    temporary = target.with_name(f".syncthing.phototagger-{os.getpid()}.tmp")
    try:
        shutil.copyfile(source, temporary)
        _sync(temporary)
        try:
            os.link(temporary, target)  # unlike a rename, this can't overwrite a file that just appeared
        except FileExistsError:
            raise
        except OSError:  # exFAT and many network shares have no hard links
            _copy_new(temporary, target)
    except FileExistsError as error:
        raise Skip(f"{target.name} just appeared, so it was left alone.") from error
    finally:
        temporary.unlink(missing_ok=True)


def _copy_new(source: Path, target: Path) -> None:
    with open(target, "xb") as handle:  # fails if the file exists
        try:
            with open(source, "rb") as content:
                shutil.copyfileobj(content, handle)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            target.unlink(missing_ok=True)
            raise


def _aside_one(con: sqlite3.Connection, config: Config, batch: int, row: sqlite3.Row) -> None:
    """Move a duplicate out of the library. The copy in the data folder is what undo puts back."""
    copy = con.execute("SELECT * FROM copies WHERE file_id = ? AND dismissed = 0", (row["id"],)).fetchone()
    kept = con.execute("SELECT f.*, p.aside FROM files f LEFT JOIN planned p ON p.file_id = f.id WHERE f.id = ? AND f.gone = 0",
                       (row["aside"],)).fetchone()  # fmt: skip
    if not copy or not kept or copy["original_id"] != kept["id"]:
        raise Skip("The photo this is a copy of can't be found, so this one was kept.")
    if kept["aside"]:
        raise Skip("The photo this is a copy of is planned to move out too, so this one was kept.")
    target, better = config.library / row["path"], config.library / kept["path"]
    _check_unchanged(target, row)
    if target.suffix.lower() in metadata.SIDECAR and metadata.sidecar(target).exists():
        raise Skip("It has an .xmp file beside it, which would be left behind, so this copy was kept.")
    try:
        _check_unchanged(better, kept)
    except (Skip, OSError) as error:
        raise Skip("The photo this is a copy of changed or is missing, so this one was kept.") from error
    before = _sha(target)
    if copy["exact"] and _sha(better) != before:
        raise Skip("The two files turned out to be different, so this one was kept.")

    folder = config.data / "originals" / str(batch)
    folder.mkdir(parents=True, exist_ok=True)
    original = folder / f"{row['id']}{target.suffix.lower()}"
    try:
        shutil.copyfile(target, original)
        _sync(original)
        if _sha(original) != before:
            raise Skip("The file changed while it was being copied. Scan and try again.")
        new = {"aside": kept["id"], "aside_path": kept["path"]}
        con.execute(
            "INSERT INTO applied (batch, file_id, path, original, before_sha, after_sha, old, new, state) "
            "VALUES (?, ?, ?, ?, ?, '', '{}', ?, 'writing')",
            (batch, row["id"], row["path"], str(original.relative_to(config.data)), before, json.dumps(new)),
        )
        con.commit()
        try:
            _check_unchanged(target, row)
            target.unlink()
        except BaseException:
            con.execute("DELETE FROM applied WHERE batch = ? AND file_id = ? AND state = 'writing'", (batch, row["id"]))
            con.commit()
            raise
    except BaseException:
        original.unlink(missing_ok=True)
        raise
    _set_aside(con, batch, row["id"])
    con.commit()


def _set_aside(con: sqlite3.Connection, batch: int, file_id: int) -> None:
    con.execute("UPDATE applied SET state = 'done' WHERE batch = ? AND file_id = ?", (batch, file_id))
    con.execute("UPDATE files SET gone = 1 WHERE id = ?", (file_id,))
    con.execute("DELETE FROM planned WHERE file_id = ?", (file_id,))


def undo(config: Config, batch: int, progress: Callable[[int], None] = lambda done: None) -> dict:
    """Put the untouched copies of one batch back. Its values return to the plan."""
    con = db.connect(config.db_path)
    try:
        recover(con, config)
        rows = con.execute(
            "SELECT a.*, f.path now_path, f.gone FROM applied a JOIN files f ON f.id = a.file_id "
            "WHERE a.batch = ? AND a.state = 'done' ORDER BY a.path",
            (batch,),
        ).fetchall()
        restored, skipped = 0, []
        for number, row in enumerate(rows, 1):
            try:
                _undo_one(con, config, row)
                restored += 1
            except (Skip, OSError, RuntimeError) as error:
                con.rollback()
                skipped.append({"path": row["now_path"], "reason": str(error)})
            progress(number)
        rules.refresh(con)
        con.commit()
        return {"action": "undo", "written": restored, "skipped": skipped}
    finally:
        con.close()


def _undo_one(con: sqlite3.Connection, config: Config, row: sqlite3.Row) -> None:
    target, original = config.library / row["now_path"], config.data / row["original"]
    new = json.loads(row["new"])
    beside = metadata.sidecar(target) if new.get("sidecar") else None
    if (row["before_sha"] or not beside) and (not original.is_file() or _sha(original) != row["before_sha"]):
        raise Skip("The untouched copy is missing or damaged.")
    if new.get("aside"):
        return _bring_back(con, config, row, original, new)
    if row["gone"] or not target.is_file() or target.is_symlink():
        raise Skip("The file is no longer in the photo folder. The untouched copy is kept.")
    written = beside or target
    if not written.is_file() or written.is_symlink() or _sha(written) != row["after_sha"]:
        raise Skip(f"{'Its .xmp file' if beside else 'The file'} changed again after it was written, so it was left alone.")
    if row["before_sha"]:
        _swap(original, written)
    else:
        written.unlink()  # the app made this .xmp file
    meta = metadata.read_batch([target])[str(target)]
    con.execute("UPDATE applied SET state = 'undone' WHERE batch = ? AND file_id = ?", (row["batch"], row["file_id"]))
    _store(con, row["file_id"], target, meta)
    con.execute(
        "INSERT INTO planned (file_id, lat, lon, place_from, taken, taken_from, created, place_source, date_source, zone, zone_from) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (file_id) DO UPDATE SET "
        "place_source = iif(lat IS NULL, excluded.place_source, place_source), "
        "date_source = iif(taken IS NULL, excluded.date_source, date_source), "
        "zone = coalesce(zone, excluded.zone), zone_from = coalesce(zone_from, excluded.zone_from), "
        "lat = coalesce(lat, excluded.lat), lon = coalesce(lon, excluded.lon), "
        "place_from = coalesce(place_from, excluded.place_from), "
        "taken = coalesce(taken, excluded.taken), taken_from = coalesce(taken_from, excluded.taken_from)",
        (row["file_id"], new["lat"], new["lon"], new["place_from"], new["taken"], new["taken_from"], scan._now(),
         new.get("place_source"), new.get("date_source"), new.get("zone"), new.get("zone_from")),
    )
    con.commit()
    original.unlink(missing_ok=True)


def _bring_back(con: sqlite3.Connection, config: Config, row: sqlite3.Row, original: Path, new: dict) -> None:
    target = config.library / row["path"]
    if not config.library.is_dir():
        raise Skip("The photo folder isn't there. Is the drive connected?")
    if target.is_symlink() or target.exists():
        raise Skip("Another file has its name now, so it stays set aside.")
    target.parent.mkdir(parents=True, exist_ok=True)
    _create(original, target)
    meta = metadata.read_batch([target])[str(target)]
    con.execute("UPDATE applied SET state = 'undone' WHERE batch = ? AND file_id = ?", (row["batch"], row["file_id"]))
    con.execute("UPDATE files SET gone = 0, path = ? WHERE id = ?", (row["path"], row["file_id"]))
    _store(con, row["file_id"], target, meta)
    con.execute("UPDATE compared SET mtime_ns = (SELECT mtime_ns FROM files WHERE id = file_id) WHERE file_id = ?", (row["file_id"],))
    con.execute("INSERT OR IGNORE INTO copies (file_id, original_id, exact) SELECT ?, id, fingerprint = "
                "(SELECT fingerprint FROM files WHERE id = ?) FROM files WHERE id = ?",
                (row["file_id"], row["file_id"], new["aside"]))  # fmt: skip
    con.commit()
    original.unlink()


def recover(con: sqlite3.Connection, config: Config) -> None:
    """Settle writes that a crash or power cut interrupted."""
    for row in con.execute("SELECT * FROM applied WHERE state = 'writing'").fetchall():
        target = config.library / row["path"]
        if json.loads(row["new"]).get("aside") and target.parent.is_dir() and not target.exists():
            _set_aside(con, row["batch"], row["file_id"])  # it had just been moved out
            continue
        if json.loads(row["new"]).get("sidecar"):
            if not target.is_file():
                continue
            target = metadata.sidecar(target)
            if not target.is_file():  # it was never made
                con.execute("DELETE FROM applied WHERE batch = ? AND file_id = ?", (row["batch"], row["file_id"]))
                continue
        if not target.is_file():
            continue  # perhaps the drive is not connected; decide later
        key = (row["batch"], row["file_id"])
        if _sha(target) == row["after_sha"]:
            con.execute("UPDATE applied SET state = 'done' WHERE batch = ? AND file_id = ?", key)
            con.execute("DELETE FROM planned WHERE file_id = ?", (row["file_id"],))
            if json.loads(row["new"]).get("sidecar"):  # a scan only looks again when the video itself changes
                video = config.library / row["path"]
                _store(con, row["file_id"], video, metadata.read_batch([video])[str(video)])
        else:  # the swap never happened
            con.execute("DELETE FROM applied WHERE batch = ? AND file_id = ?", key)
    con.commit()


def _write(edited: Path, original: Path, video: bool, place, taken: datetime | None, zone: str | None) -> None:
    lines = []
    if place:
        lat, lon = place
        if video:
            # Apps differ in which of these they read. Google ignores more than five decimals.
            value = f"{lat:.5f} {lon:.5f}"
            lines += [f"-{group}:GPSCoordinates={value}" for group in ("Keys", "UserData", "ItemList")]
        else:
            # Clear the whole group first, so no altitude or time from another place stays behind.
            lines += [
                "-GPS:all=", "-XMP-exif:GPSLatitude=", "-XMP-exif:GPSLongitude=", "-XMP-exif:GPSAltitude=",
                f"-GPS:GPSLatitude={abs(lat):.7f}", f"-GPS:GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                f"-GPS:GPSLongitude={abs(lon):.7f}", f"-GPS:GPSLongitudeRef={'E' if lon >= 0 else 'W'}",
            ]  # fmt: skip
    if taken and video:
        # Phones store the local time with its offset, and UTC in the older fields. Apps differ in which they read.
        offset = f"{zones.aware(taken, zone):%z}"
        value = f"{zones.utc(taken, zone):%Y:%m:%d %H:%M:%S}"
        lines += [f"-Keys:CreationDate={taken:%Y:%m:%d %H:%M:%S}{offset[:3]}:{offset[3:5]}"]
        lines += [f"-QuickTime:{name}={value}" for name in ("CreateDate", "TrackCreateDate", "MediaCreateDate")]
        # These would contradict the new date.
        lines += ["-UserData:DateTimeOriginal=", "-Keys:DateTimeOriginal=", "-ItemList:ContentCreateDate=", "-UserData:ContentCreateDate=",
                  "-Keys:ContentCreateDate=", "-XMP-exif:DateTimeOriginal=", "-XMP-photoshop:DateCreated=", "-XMP-xmp:CreateDate="]  # fmt: skip
    elif taken:
        value = f"{taken:%Y:%m:%d %H:%M:%S}"
        lines += [
            f"-ExifIFD:DateTimeOriginal={value}", f"-ExifIFD:CreateDate={value}",
            # These would contradict or shift the new date.
            "-ExifIFD:OffsetTimeOriginal=", "-ExifIFD:OffsetTimeDigitized=",
            "-ExifIFD:SubSecTimeOriginal=", "-ExifIFD:SubSecTimeDigitized=",
            "-XMP-exif:DateTimeOriginal=", "-XMP-photoshop:DateCreated=", "-XMP-xmp:CreateDate=",
        ]  # fmt: skip
    lines += _tags(original, bool(place), taken is not None)
    _exiftool(lines, ["-overwrite_original", str(edited)])


def _exiftool(lines: list[str], target: list[str]) -> None:
    result = subprocess.run(
        ["exiftool", "-config", "", "-q", "-n", "-charset", "utf8", "-@", "-", *target],
        input="\n".join(lines).encode(), capture_output=True, check=False,
    )  # fmt: skip
    if result.returncode:
        said = [line.split(" - /")[0] for line in result.stderr.decode("utf-8", "replace").splitlines() if line.strip()]
        # Warnings come first, but they aren't why it stopped.
        errors = [line for line in said if line.startswith("Error")] or said or ["unknown error"]
        kind = Damaged if any(line.startswith(("Error: Error reading ", "Error: [minor] Error reading ")) for line in errors) else Skip
        raise kind(f"exiftool couldn't write to it: {'; '.join(errors)}")


def _drop_lost_previews(edited: Path, original: Path) -> None:
    """Remove pointers to a preview that isn't there. Every other byte of the metadata stays as it is, so nothing gets rounded."""
    edited.write_bytes(_without_lost_previews(edited.read_bytes()))
    before, after = _exif(original), _exif(edited)
    lost = sorted(name for name in before.keys() | after.keys() if name not in PREVIEW and after.get(name) != before.get(name))
    if lost:
        raise Skip(f"Its metadata is damaged, and repairing it would change {', '.join(lost)}, so it was left alone.")


def _without_lost_previews(jpeg: bytes) -> bytes:
    data, at = bytearray(jpeg), 2
    while data[at : at + 1] == b"\xff" and 0xE0 <= data[at + 1] <= 0xEF:
        length = int.from_bytes(data[at + 2 : at + 4], "big")
        if data[at + 4 : at + 10] == b"Exif\0\0":
            start, end = at + 10, at + 2 + length
            block = data[start:end]
            _drop_pointers(block)
            data[start:end] = block
        at += 2 + length
    return bytes(data)


def _drop_pointers(block: bytearray) -> None:
    """Edit one EXIF block in place. Positions in it are absolute, so its length must not change."""
    order = "<" if block[:2] == b"II" else ">"
    try:
        (at,), seen = struct.unpack_from(order + "I", block, 4), set()
        while at and at not in seen:
            seen.add(at)
            (count,) = struct.unpack_from(order + "H", block, at)
            size = 2 + count * 12 + 4
            (following,) = struct.unpack_from(order + "I", block, at + size - 4)
            entries = [bytes(block[at + 2 + n * 12 : at + 14 + n * 12]) for n in range(count)]
            # 0x0201 is where the preview starts, 0x0202 how long it is, 0x0103 how it is compressed.
            values = {tag: value for tag, _, _, value in (struct.unpack(order + "HHII", entry) for entry in entries)}
            if 0x0201 in values and 0x0202 in values and values[0x0201] + values[0x0202] > len(block):
                kept = [entry for entry in entries if struct.unpack(order + "H", entry[:2])[0] not in (0x0201, 0x0202, 0x0103)]
                table = struct.pack(order + "H", len(kept)) + b"".join(kept) + struct.pack(order + "I", following)
                block[at : at + size] = table.ljust(size, b"\0")
            at = following
    except struct.error as error:
        raise Skip("Its metadata is too damaged to repair, so it was left alone.") from error


def _exif(path: Path) -> dict[str, object]:
    result = subprocess.run(
        ["exiftool", "-config", "", "-json", "-q", "-n", "-b", "-EXIF:all", "-MakerNotes:all", "-MakerNoteUnknown", str(path)],
        capture_output=True, check=False,
    )  # fmt: skip
    found = json.loads(result.stdout or b"[{}]")[0]
    found.pop("SourceFile", None)
    return found


def _tags(original: Path, place: bool, taken: bool) -> list[str]:
    """Mark the guess. Immich reads only the first tag list it finds, so existing tags are carried along."""
    result = subprocess.run(
        ["exiftool", "-config", "", "-json", "-q", "-charset", "filename=utf8", "-XMP-digiKam:TagsList",
         "-XMP-lr:HierarchicalSubject", "-XMP-dc:Subject", "-IPTC:Keywords", str(original)],
        capture_output=True, check=False,
    )  # fmt: skip
    found = json.loads(result.stdout or b"[{}]")[0]
    tags: list[str] = []
    for name in ("TagsList", "HierarchicalSubject", "Subject", "Keywords"):
        if name in found:
            values = found[name] if isinstance(found[name], list) else [found[name]]
            tags = [str(value).replace("|", "/") if name == "HierarchicalSubject" else str(value) for value in values]
            break
    return _tag_lines(tags, place, taken)


def _tag_lines(tags: list[str], place: bool, taken: bool) -> list[str]:
    tags += [tag for tag, used in (("Inferred/Place", place), ("Inferred/Date", taken)) if used]
    # A line break would start a new exiftool argument, so such a tag is not repeated.
    return [f"-XMP-digiKam:TagsList={tag}" for tag in dict.fromkeys(tags) if not {"\n", "\r"} & set(tag)]


def _verify(original: Path, edited: Path, place, taken: datetime | None) -> metadata.Metadata:
    if _picture(original) != _picture(edited) or edited.stat().st_size < original.stat().st_size - 64 * 1024:
        raise Skip("The check after writing found a difference in the picture itself.")
    meta = metadata.read_batch([edited])[str(edited)]
    _check_values(meta, place, taken)
    return meta


def _check_values(meta: metadata.Metadata, place, taken: datetime | None) -> None:
    placed = place is None or (
        meta.lat is not None and abs(meta.lat - place[0]) < 2e-5 and abs(meta.lon - place[1]) < 2e-5
    )
    if not placed or (taken and meta.taken != taken):
        raise Skip("The check after writing found the wrong value.")


def _picture(path: Path) -> str:
    """A hash of the image or video data alone, without metadata."""
    result = subprocess.run(
        ["exiftool", "-config", "", "-s3", "-api", "requesttags=imagedatahash", "-ImageDataHash", str(path)],
        capture_output=True, check=False,
    )  # fmt: skip
    value = result.stdout.decode().strip()
    if not value:
        raise Skip("The picture can't be checked after writing, so it was left alone.")
    return value


def _check_unchanged(target: Path, row: sqlite3.Row) -> None:
    info = target.lstat()
    same = target.is_file() and not target.is_symlink() and (info.st_size, info.st_mtime_ns) == (row["size"], row["mtime_ns"])
    if not same or scan.fingerprint(target, info.st_size) != row["fingerprint"]:
        raise Skip("The file changed since the last scan. Scan and try again.")


def _swap(source: Path, target: Path) -> None:
    """Replace target with a copy of source in one step. The modified time becomes now, so backups notice."""
    # Syncthing ignores this name pattern, and so does our scan.
    temporary = target.with_name(f".syncthing.phototagger-{os.getpid()}.tmp")
    try:
        shutil.copyfile(source, temporary)
        shutil.copymode(target, temporary)
        _sync(temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    folder = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _store(con: sqlite3.Connection, file_id: int, target: Path, meta: metadata.Metadata) -> None:
    info = target.stat()
    con.execute(
        "UPDATE files SET size = ?, mtime_ns = ?, fingerprint = ?, taken = ?, lat = ?, lon = ?, place_trust = ?, "
        "camera = ?, meta_issues = ? WHERE id = ?",
        (info.st_size, info.st_mtime_ns, scan.fingerprint(target, info.st_size),
         meta.taken.isoformat(" ", "seconds") if meta.taken else None, meta.lat, meta.lon, meta.place_trust,
         meta.camera, json.dumps(meta.issues), file_id),
    )  # fmt: skip


def _sha(path: Path) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _sync(path: Path) -> None:
    with open(path, "rb+") as handle:
        os.fsync(handle.fileno())
