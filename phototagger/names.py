"""What a filename says about when a photo was taken."""

from __future__ import annotations

import re
from datetime import date, datetime

# Chat apps name files after the day they were sent or saved.
SENT = {
    "WhatsApp": re.compile(r"^(?:(?:IMG|VID)-(\d{4})(\d\d)(\d\d)-WA\d+|WhatsApp (?:Image|Video) (\d{4})-(\d\d)-(\d\d))", re.I),
    "Signal": re.compile(r"^signal-(\d{4})-(\d\d)-(\d\d)", re.I),
    "Telegram": re.compile(r"^(?:photo|video)_(\d{4})-(\d\d)-(\d\d)_", re.I),
}
DAY = r"(?<!\d)((?:19|20)\d\d)[-_.]?(\d\d)[-_.]?(\d\d)"
CAMERA_DAY = re.compile(DAY + r"(?!\d)")
CAMERA_TIME = re.compile(DAY + r"(?:[-_ T]|\sat\s)(\d\d)[-_.:]?(\d\d)[-_.:]?(\d\d)(?:\d{3})?(?!\d)")


def sent(name: str) -> tuple[date, str] | None:
    """The day a chat app sent or saved the file, and which app. The photo is from then or earlier."""
    for app, pattern in SENT.items():
        if match := pattern.match(name):
            try:
                return date(*(int(part) for part in match.groups() if part)), app
            except ValueError:
                return None
    return None


def sent_day(name: str) -> date | None:
    found = sent(name)
    return found and found[0]


def named_time(name: str) -> tuple[datetime, bool] | None:
    """When a camera says it took the photo, and whether the time of day is known. If not, the time is noon."""
    if sent(name):
        return None
    # Pixel phones put UTC in the name, so only the day is roughly right.
    if (match := CAMERA_TIME.search(name)) and not name.upper().startswith("PXL_"):
        try:
            return datetime(*map(int, match.groups())), True
        except ValueError:
            pass  # perhaps the digits after the day are a counter
    if match := CAMERA_DAY.search(name):
        try:
            return datetime(*map(int, match.groups()), 12), False
        except ValueError:
            return None
    return None
