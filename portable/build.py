#!/usr/bin/env python3
"""Build the portable folder: python3 portable/build.py OUTPUT_FOLDER

Downloads Python, Perl, exiftool and ffmpeg for 64-bit Linux, checks them, and packs what PhotoTagger needs.
"""

import hashlib
import io
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

GITHUB = "https://github.com"
PARTS = {
    "python": (f"{GITHUB}/astral-sh/python-build-standalone/releases/download/20261215/"
               "cpython-3.13.18%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
               "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7"),
    "perl": (f"{GITHUB}/skaji/relocatable-perl/releases/download/5.44.0.1/perl-linux-amd64.tar.gz",
             "2e30ac0797cbd1de563ea9efd04f49391f9f389aa97d5b28fca3a96f7bc15926"),
    "exiftool": (f"{GITHUB}/exiftool/exiftool/archive/refs/tags/13.68.tar.gz", "d258d058c14feaefbffcc6a1776c45cadd1d29ee3fa6ff5533f558ca8c8a9523"),
    "ffmpeg": ("https://files.pythonhosted.org/packages/5d/14/3b70aad546d18016d41ab45f41046ea0ab857a9b353fdf12f3f07a7a6f15/imageio_ffmpeg-0.8.2-py3-none-manylinux_2_28_x86_64.whl", "4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1"),
}  # fmt: skip
# Not needed to run PhotoTagger.
SKIP = re.compile(
    r"python/(include|share)/|python/lib/(tcl|tk|itcl|thread|pkgconfig|libtcl|libtk)|python/lib/python3\.\d+/"
    r"(test|idlelib|tkinter|turtledemo|ensurepip|lib2to3|site-packages|pydoc_data|config-)|/__pycache__/|\.a$|\.pod$|\.h$"
    r"|unicore/(TestNorm|Name)\.pl$|/Unicode/Collate/|/CPAN|/Module/CoreList|/(ExtUtils|Test2?|TAP|Pod/Perldoc)/"
)
EXIFTOOL = '#!/bin/sh\nhere=${0%/*}/..\nexec "$here/perl/bin/perl" "$here/exiftool/exiftool" "$@"\n'


def fetch(name: str, cache: Path) -> bytes:
    url, wanted = PARTS[name]
    kept = cache / wanted
    if not kept.is_file():
        print(f"Downloading {name}", flush=True)
        with urllib.request.urlopen(url, timeout=300) as response:
            content = response.read()
        if hashlib.sha256(content).hexdigest() != wanted:
            sys.exit(f"{name} is not the expected file: {hashlib.sha256(content).hexdigest()}")
        cache.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(content)
    return kept.read_bytes()


def unpack(content: bytes, target: Path, keep) -> None:
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:
        for member in archive:
            name = keep(member.name)
            if member.isfile() and name and not SKIP.search(name):
                place = target / name
                place.parent.mkdir(parents=True, exist_ok=True)
                place.write_bytes(archive.extractfile(member).read())
                place.chmod(0o755 if member.mode & 0o100 else 0o644)


def tools(target: Path, cache: Path, licenses: Path) -> None:
    unpack(fetch("python", cache), target, lambda name: None if "/bin/" in name and not re.search(r"/python3\.\d+$", name) else name)
    [python] = (target / "python/bin").iterdir()
    python.rename(python.with_name("python3"))

    unpack(fetch("perl", cache), target, lambda name: None if "/bin/" in name and not name.endswith("/perl") else name.replace("perl-linux-amd64", "perl", 1))
    unpack(fetch("exiftool", cache), target, lambda name: (
        lambda rest: f"exiftool/{rest}" if rest == "exiftool" or rest.startswith("lib/") else None)(name.partition("/")[2]))  # fmt: skip
    (target / "bin").mkdir()
    (target / "bin/exiftool").write_text(EXIFTOOL)
    with zipfile.ZipFile(io.BytesIO(fetch("ffmpeg", cache))) as wheel:
        [name] = [each for each in wheel.namelist() if "/binaries/ffmpeg-" in each]
        (target / "bin/ffmpeg").write_bytes(wheel.read(name))
    for each in ("exiftool", "ffmpeg"):
        (target / "bin" / each).chmod(0o755)
    licenses.mkdir()
    shutil.copyfile(next((target / "python/lib").glob("python3.*/LICENSE.txt")), licenses / "python.txt")


def build(output: Path) -> None:
    repo = Path(__file__).resolve().parent.parent
    if output.exists():
        sys.exit(f"{output} already exists. Choose a new folder.")
    app = output / "app"
    app.mkdir(parents=True)
    shutil.copytree(repo / "phototagger", app / "phototagger", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("start.sh", "PhotoTagger.html", "README.txt"):
        shutil.copyfile(repo / "portable" / name, output / name)
    (output / "start.sh").chmod(0o755)
    with tempfile.TemporaryDirectory() as folder:
        tools(Path(folder), Path.home() / ".cache/phototagger-build", app / "licenses")
        shutil.copyfile(repo / "LICENSE", app / "licenses/phototagger.txt")
        shutil.copyfile(repo / "portable/LICENSES.txt", app / "licenses/README.txt")
        with tarfile.open(app / "tools.tar.gz", "w:gz", compresslevel=9) as archive:
            for each in sorted(Path(folder).iterdir()):
                archive.add(each, each.name)
    (app / "tools.id").write_text(hashlib.sha256("".join(part[1] for part in PARTS.values()).encode() + EXIFTOOL.encode() + SKIP.pattern.encode()).hexdigest()[:12] + "\n")
    print(f"Built {output}")


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve())
