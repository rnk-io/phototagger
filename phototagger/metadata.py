"""Read metadata with exiftool. Nothing here can write: no tag assignment is ever passed."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# "-config ''" must come first. It stops a user config file from changing behavior.
READ_ARGS = [
    "exiftool", "-config", "", "-json", "-n", "-a", "-G1", "-q", "-q",
    "-charset", "filename=utf8",
    "-DateTimeOriginal", "-CreateDate", "-CreationDate",
    "-GPSLatitude", "-GPSLongitude", "-GPSAltitude", "-GPSDateStamp", "-GPSTimeStamp",
    "-Make", "-Model", "-Error",
]  # fmt: skip

# exiftool can't write to these, so their values are kept in an .xmp file beside them.
SIDECAR = {".avi", ".mpg", ".mpeg", ".mkv", ".wmv", ".bmp"}

STANDARD = re.compile(r"^(\d{4}):(\d\d):(\d\d) (\d\d):(\d\d):(\d\d)")
ODD = re.compile(r"^(\d{4})[-/.:](\d\d)[-/.:](\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d))?)?")


@dataclass
class Metadata:
    taken: datetime | None = None
    lat: float | None = None
    lon: float | None = None
    place_trust: str | None = None
    camera: str | None = None
    # (code, detail) pairs that can only be seen in the raw metadata
    issues: list[tuple[str, str]] = field(default_factory=list)


def sidecar(path: Path) -> Path:
    """The name Immich, digiKam and darktable use: clip.avi.xmp."""
    return path.with_name(path.name + ".xmp")


def read_batch(paths: list[Path]) -> dict[str, Metadata]:
    """Read many files, with the values from their .xmp file for formats that need one. Keys are the paths as given."""
    found = _read(paths)
    beside = {str(sidecar(path)): str(path) for path in paths if path.suffix.lower() in SIDECAR and sidecar(path).is_file()}
    if beside:
        for name, extra in _read([Path(name) for name in beside]).items():
            meta = found.get(beside[name])
            if not meta:
                continue
            if extra.taken:
                meta.taken, meta.issues = extra.taken, [*(i for i in meta.issues if i[0] != "odd_date"), *extra.issues]
            if extra.lat is not None:
                meta.lat, meta.lon, meta.place_trust = extra.lat, extra.lon, extra.place_trust
    return found


def _read(paths: list[Path]) -> dict[str, Metadata]:
    """One exiftool run."""
    result = subprocess.run(
        [*READ_ARGS, "-@", "-"],
        input="\n".join(map(str, paths)).encode("utf-8", "surrogateescape"),
        capture_output=True,
        check=False,
    )
    # exiftool exits 1 when any single file has a problem, so judge by the output.
    try:
        rows = json.loads(result.stdout.decode("utf-8", "replace") or "[]")
    except json.JSONDecodeError as error:
        raise RuntimeError(f"exiftool returned unreadable output: {error}") from error
    if not rows and paths:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"exiftool failed: {message or 'no output'}")
    return {row["SourceFile"]: interpret(row) for row in rows}


def interpret(row: dict) -> Metadata:
    tags: dict[str, list[tuple[str, object]]] = {}
    for key, value in row.items():
        group, _, name = key.rpartition(":")
        tags.setdefault(name, []).append((group, value))

    meta = Metadata()
    if "Error" in tags:
        meta.issues.append(("unreadable", str(tags["Error"][0][1])))
    _date(tags, meta)
    _place(tags, meta)
    make = str(_first(tags, "Make") or "").strip()
    model = str(_first(tags, "Model") or "").strip()
    name = model if model.lower().startswith(make.lower()) else f"{make} {model}"
    meta.camera = name.strip() or None
    return meta


def _first(tags: dict, name: str):
    return tags[name][0][1] if name in tags else None


def _date(tags: dict, meta: Metadata) -> None:
    # CreationDate is what phones use for the local time of a video.
    odd: str | None = None
    for name in ("DateTimeOriginal", "CreationDate", "CreateDate"):
        for _, value in tags.get(name, []):
            text = str(value).strip()
            standard = STANDARD.match(text)
            match = standard or ODD.match(text)
            if not match:
                continue
            try:
                taken = datetime(*(int(part or 0) for part in match.groups()))
            except ValueError:  # includes 0000:00:00
                continue
            if standard:
                meta.taken = taken
                return
            if odd is None:
                odd, meta.taken = text, taken
    if odd is not None:
        meta.issues.append(("odd_date", f'Stored as "{odd}", which other apps may not read'))


def _place(tags: dict, meta: Metadata) -> None:
    lat, lon = _coordinate(tags, "GPSLatitude"), _coordinate(tags, "GPSLongitude")
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return
    if lat == 0 and lon == 0:
        return  # what devices write when they had no fix
    meta.lat, meta.lon = lat, lon
    recorded = any(name in tags for name in ("GPSDateStamp", "GPSTimeStamp", "GPSAltitude"))
    meta.place_trust = "recorded" if recorded else "unconfirmed"


def _coordinate(tags: dict, name: str) -> float | None:
    # Only the Composite and XMP values carry the N/S and E/W sign.
    values = dict(tags.get(name, []))
    for group in ("Composite", "XMP-exif"):
        if group in values:
            try:
                return float(values[group])
            except (TypeError, ValueError):
                return None
    return None
