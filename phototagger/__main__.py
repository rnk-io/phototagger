"""Command line: python3 -m phototagger [serve|scan]"""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from . import launcher, scan, web
from .app import App
from .config import ConfigError


def _tell(message: str) -> None:
    """Started from the app menu there is no terminal, so show a notification too."""
    print(f"phototagger: {message}", file=sys.stderr)
    if not sys.stderr.isatty() and shutil.which("notify-send"):
        subprocess.run(["notify-send", "PhotoTagger", message], check=False)


def _running(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/", timeout=3) as response:
            return response.headers.get("Server", "").startswith("PhotoTagger")
    except urllib.error.HTTPError as error:
        return error.headers.get("Server", "").startswith("PhotoTagger")
    except OSError:
        return False


def main() -> int:
    env = os.environ.get
    parser = argparse.ArgumentParser(prog="phototagger", description="Find photos with missing or doubtful metadata.")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "scan", "install", "uninstall"],
                        help="run the web page (the default), scan once, or add or remove the app menu entry")  # fmt: skip
    parser.add_argument("--library", default=env("PHOTOTAGGER_LIBRARY"),
                        help="photo folder, only ever read (default: the one chosen in the page)")  # fmt: skip
    parser.add_argument("--data", default=env("PHOTOTAGGER_DATA", str(Path.home() / ".local/share/phototagger")),
                        help="folder for the app's own database (default: %(default)s)")  # fmt: skip
    parser.add_argument("--host", default=env("PHOTOTAGGER_HOST", "127.0.0.1"), help="address to listen on")
    parser.add_argument("--port", type=int, default=int(env("PHOTOTAGGER_PORT", "8420")))
    parser.add_argument("--scan-minutes", type=int, default=int(env("PHOTOTAGGER_SCAN_MINUTES", "60")),
                        help="minutes between scans, or 0 to scan only on request")  # fmt: skip
    parser.add_argument("--open", action="store_true", help="open the page in your browser")
    args = parser.parse_args()
    if args.command in ("install", "uninstall"):
        print(launcher.install() if args.command == "install" else launcher.uninstall())
        return 0
    if not shutil.which("exiftool"):
        _tell("exiftool is not installed (on Fedora: sudo dnf install perl-Image-ExifTool)")
        return 2

    try:
        app = App(args.data, args.library)
        if args.command == "scan":
            if not app.config:
                parser.error(app.error or "choose a folder with --library")
            print(scan.scan(app.config))
            return 0
        password, tiles = env("PHOTOTAGGER_PASSWORD"), env("PHOTOTAGGER_TILES", web.TILES)
        server = web.make_server(app, args.host, args.port, password, tiles)
    except (ConfigError, scan.ScanError, ValueError, OSError) as error:
        if isinstance(error, OSError) and error.errno == errno.EADDRINUSE:
            if args.open and _running(args.host, args.port):
                webbrowser.open(f"http://{args.host}:{args.port}")
                return 0
            error = f"Port {args.port} is in use. PhotoTagger may already be running at http://{args.host}:{args.port}"
        _tell(str(error))
        return 1

    if args.scan_minutes:
        app.repeat(args.scan_minutes)
    address = f"http://{args.host}:{args.port}"
    print(f"PhotoTagger is at {address}  (Ctrl+C stops it)", flush=True)
    if args.open:
        threading.Timer(0.5, webbrowser.open, [address]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
