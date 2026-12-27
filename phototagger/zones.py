"""Time zones, needed only for videos: their dates are stored in UTC."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones


@lru_cache(maxsize=1)
def names() -> list[str]:
    return sorted(name for name in available_timezones() if "/" in name and not name.startswith(("Etc/", "posix/", "right/")))


def valid(name: str) -> bool:
    return name in available_timezones()


@lru_cache(maxsize=1)
def here() -> str:
    """This computer's time zone."""
    for candidate in (os.environ.get("TZ", ""), str(Path("/etc/localtime").resolve()).partition("zoneinfo/")[2]):
        if candidate and valid(candidate):
            return candidate
    return "UTC"


@lru_cache(maxsize=4096)
def at(lat: float, lon: float) -> str | None:
    """The time zone of the nearest town, from the list inside exiftool 12.78 or newer. Works offline."""
    result = subprocess.run(
        ["exiftool", "-config", "", "-json", "-q", "-api", f"geolocation={lat:.4f},{lon:.4f}", "-GeolocationTimeZone"],
        capture_output=True, check=False, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        name = json.loads(result.stdout)[0].get("GeolocationTimeZone")
    except (ValueError, IndexError):
        return None  # an older exiftool
    return name if name and valid(name) else None


def aware(taken: datetime, zone: str) -> datetime:
    return taken.replace(tzinfo=ZoneInfo(zone))


def utc(taken: datetime, zone: str) -> datetime:
    return aware(taken, zone).astimezone(timezone.utc)


def many(places: list[tuple[float, float]]) -> list[str | None]:
    """Like at(), for many places in one exiftool run."""
    if not places:
        return []
    lines = [line for lat, lon in places for line in ("-json", "-q", "-api", f"geolocation={lat:.4f},{lon:.4f}", "-GeolocationTimeZone", "-execute")]
    result = subprocess.run(["exiftool", "-config", "", "-@", "-"], input="\n".join(lines).encode(), capture_output=True, check=False)
    decoder, text, found = json.JSONDecoder(), result.stdout.decode("utf-8", "replace"), []
    position = text.find("[")
    while position >= 0:
        try:
            value, end = decoder.raw_decode(text, position)
        except ValueError:
            break
        found.append(value[0].get("GeolocationTimeZone") if value else None)
        position = text.find("[", end)
    if len(found) != len(places):
        return [at(*place) for place in places]  # an answer is missing, so it isn't clear which is which
    return [name if name and valid(name) else None for name in found]
