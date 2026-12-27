"""Where the photos are and where the app keeps its own files."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from . import db


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    library: Path
    data: Path  # this library's own database and previews
    # A file whose inode changed this recently may still be copying.
    settle_seconds: int = 60

    @classmethod
    def create(cls, library: str, data: str, settle_seconds: int = 60) -> "Config":
        lib = Path(library).expanduser().resolve()
        root = Path(data).expanduser().resolve()
        if not lib.is_dir():
            raise ConfigError(f"Folder not found: {lib}")
        if root == lib or lib in root.parents:
            raise ConfigError(f"That folder contains the app's own data ({root}). Choose a folder with only photos.")
        folder = _data_folder(root, lib)
        folder.mkdir(parents=True, exist_ok=True)
        return cls(lib, folder, settle_seconds)

    @property
    def db_path(self) -> Path:
        return self.data / "phototagger.db"

    @property
    def thumbs(self) -> Path:
        return self.data / "thumbs"


def _data_folder(root: Path, library: Path) -> Path:
    """The first library uses the data folder itself. Others get a subfolder each."""
    first = root / "phototagger.db"
    own = root / "libraries" / hashlib.sha256(str(library).encode()).hexdigest()[:16]
    if (own / "phototagger.db").is_file():
        return own
    if not first.is_file():
        return root
    con = db.connect(first)
    try:
        owner = db.get_state(con, "library")
    finally:
        con.close()
    if owner in (None, str(library)):
        return root
    return own
