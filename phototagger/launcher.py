"""An entry in the desktop's app menu, so no terminal is needed. Linux only."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ICON = Path(__file__).parent / "static" / "icon.svg"


def _places() -> tuple[Path, Path]:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return data / "applications/phototagger.desktop", data / "icons/hicolor/scalable/apps/phototagger.svg"


def _command() -> list[str]:
    script = Path(__file__).resolve().parent.parent / "start.sh"
    if script.is_file():
        return ["/bin/sh", str(script)]
    return [sys.executable, "-m", "phototagger", "--open"]  # installed with pipx or pip


def _quote(part: str) -> str:
    """The desktop entry format has its own rules."""
    for special in ("\\", '"', "`", "$"):
        part = part.replace(special, f"\\{special}")
    return '"' + part.replace("\\", "\\\\").replace("%", "%%") + '"'


def install() -> str:
    entry, icon = _places()
    for target in (entry, icon):
        target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON, icon)
    entry.write_text(
        "[Desktop Entry]\nType=Application\nName=PhotoTagger\nComment=Fix missing dates and places of photos\n"
        f"Exec={' '.join(map(_quote, _command()))}\nIcon=phototagger\nTerminal=false\nCategories=Graphics;Photography;\n"
    )
    _renew(entry)
    return "PhotoTagger is in your app menu now. If you move its folder, run this again."


def uninstall() -> str:
    entry, icon = _places()
    for target in (entry, icon):
        target.unlink(missing_ok=True)
    _renew(entry)
    return "PhotoTagger is out of your app menu. Your photos and its records are untouched."


def _renew(entry: Path) -> None:
    if shutil.which("update-desktop-database") and entry.parent.is_dir():
        subprocess.run(["update-desktop-database", str(entry.parent)], check=False, capture_output=True)
