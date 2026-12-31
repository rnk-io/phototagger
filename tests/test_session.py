"""Tests for the portable version, which forgets everything on Quit."""

import json
import os
import shutil
import threading
import time
import unittest
import unittest.mock
import urllib.request
from pathlib import Path

from phototagger import apply, db, launcher, scan, session, web
from phototagger.app import App
from tests.test_phototagger import Base


class SessionTests(Base):
    def setUp(self):
        super().setUp()
        self.data, self.shared = self.root / "data", self.root / "shared"
        self.shared.mkdir()
        self.app = App(str(self.data), settle_seconds=0)
        self.app.shared = self.shared

    def open(self, path):
        self.app.open_library(str(path))
        self.wait()

    def wait(self):
        deadline = time.time() + 20
        while (self.app.scanning or self.app.writing) and time.time() < deadline:
            time.sleep(0.02)

    def ids(self, *paths):
        con = db.connect(self.app.config.db_path)
        found = [con.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()[0] for path in paths]
        con.close()
        return found

    def test_quit_clears_everything_but_what_was_applied(self):
        photo, other = self.photo("a.jpg"), self.photo("b.jpg")
        untouched, other_before = photo.read_bytes(), other.read_bytes()
        self.open(self.library)
        web.plan(self.app.config, self.ids("a.jpg"), {"lat": 10.0, "lon": 20.0}, None)
        self.app.start_write("apply", self.ids("a.jpg"))
        self.wait()
        web.plan(self.app.config, self.ids("b.jpg"), {"lat": 10.0, "lon": 20.0}, None)
        (self.data / "timeline.db").write_bytes(b"")
        written = photo.read_bytes()
        self.assertNotEqual(written, untouched)
        server = web.make_server(self.app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}/api"
        with urllib.request.urlopen(f"{base}/session") as answer:
            self.assertEqual(json.load(answer), {"planned": 1, "undo": 1, "aside": 0})
        with urllib.request.urlopen(urllib.request.Request(f"{base}/quit", b"{}", {"X-PhotoTagger": "1"})) as answer:
            self.assertEqual(json.load(answer), {"stopped": True, "aside": None})
        thread.join(5)
        server.server_close()
        self.assertFalse(self.data.exists())
        self.assertEqual((photo.read_bytes(), other.read_bytes()), (written, other_before))
        self.assertEqual(list(self.shared.iterdir()), [])

    def test_a_crash_keeps_the_session(self):
        photo = self.photo("a.jpg")
        untouched = photo.read_bytes()
        self.open(self.library)
        web.plan(self.app.config, self.ids("a.jpg"), {"lat": 10.0, "lon": 20.0}, None)
        apply.apply(self.app.config, self.ids("a.jpg"))
        again = App(str(self.data), settle_seconds=0)
        self.assertEqual(session.about(self.data)["undo"], 1)
        apply.undo(again.config, 1)
        self.assertEqual(photo.read_bytes(), untouched)

    def aside(self):
        photo = self.photo("trip/a.jpg")
        content = photo.read_bytes()
        self.open(self.library)
        shutil.copyfile(photo, self.library / "copy.jpg")
        self.app.start_scan()
        self.wait()
        web.plan_aside(self.app.config, self.ids("copy.jpg"))
        self.assertEqual(apply.apply(self.app.config, self.ids("copy.jpg"))["written"], 1)
        self.assertFalse((self.library / "copy.jpg").exists())
        return content

    def test_copies_moved_out_are_saved(self):
        content = self.aside()
        saved = Path(self.app.end_session())
        self.assertEqual(saved.parent, self.shared / "Set aside")
        self.assertEqual((saved / "Pictures/copy.jpg").read_bytes(), content)
        self.assertFalse(self.data.exists())

    def test_nothing_is_cleared_when_copies_cannot_be_saved(self):
        self.aside()
        with unittest.mock.patch.object(session, "_new_folder", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaisesRegex(Exception, "nothing was cleared"):
                self.app.end_session()
        self.assertEqual(session.about(self.data)["aside"], 1)

    def test_an_interrupted_write_on_a_missing_drive_keeps_the_session(self):
        self.photo("a.jpg")
        self.open(self.library)
        web.plan(self.app.config, self.ids("a.jpg"), {"lat": 10.0, "lon": 20.0}, None)
        apply.apply(self.app.config, self.ids("a.jpg"))
        con = db.connect(self.app.config.db_path)
        con.execute("UPDATE applied SET state = 'writing'")
        con.commit()
        con.close()
        away = self.library.rename(self.root / "away")
        with self.assertRaisesRegex(Exception, "interrupted"):
            self.app.end_session()
        away.rename(self.library)
        self.app.end_session()
        self.assertFalse(self.data.exists())

    def test_only_the_open_folder_is_scanned(self):
        self.photo("one/a.jpg")
        self.photo("two/b.jpg")
        self.open(self.library)
        self.photo("one/c.jpg")
        self.photo("two/d.jpg")
        (self.library / "two/b.jpg").rename(self.library / "one/b.jpg")
        self.open(self.library / "one")
        self.assertEqual(self.app.scope, "one")
        con = db.connect(self.app.config.db_path)
        rows = {row["path"]: row["status"] for row in con.execute("SELECT * FROM files WHERE gone = 0")}
        con.close()
        self.assertEqual(rows, {"one/a.jpg": "existing", "one/b.jpg": "existing", "one/c.jpg": "new"})
        scan.scan(self.app.config)
        con = db.connect(self.app.config.db_path)
        self.assertEqual(con.execute("SELECT count(*) FROM files WHERE gone = 0").fetchone()[0], 4)
        con.close()

    def test_a_drive_without_hard_links_still_never_overwrites(self):
        source, target = self.root / "source", self.root / "target"
        source.write_text("new")
        with unittest.mock.patch.object(os, "link", side_effect=PermissionError(1, "Operation not permitted")):
            apply._create(source, target)
            self.assertEqual(target.read_text(), "new")
            target.write_text("mine")
            with self.assertRaises(apply.Skip):
                apply._create(source, target)
        self.assertEqual(target.read_text(), "mine")

    def test_the_html_page_can_start_it(self):
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "xdg"), "XDG_CONFIG_HOME": str(self.root / "conf")}):
            launcher.register(Path("/mnt/my nas/PhotoTagger"))
            text = (self.root / "xdg/applications/phototagger-portable.desktop").read_text()
            self.assertIn('Exec="/bin/sh" "/mnt/my nas/PhotoTagger/start.sh" "--link" %u', text)
            self.assertIn("MimeType=x-scheme-handler/phototagger;", text)
            launcher.unregister()
            self.assertEqual([p for p in (self.root / "xdg").rglob("*") if p.is_file() and p.name != "mimeinfo.cache"], [])


if __name__ == "__main__":
    unittest.main()
