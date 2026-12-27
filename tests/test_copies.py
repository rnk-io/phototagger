"""Tests for finding chat copies and for removing a folder's records."""

import subprocess
import unittest
from pathlib import Path

from phototagger import copies, web
from phototagger.app import App
from phototagger.config import Config, ConfigError
from tests.test_phototagger import PHONE, Base


class CopyTests(Base):
    def picture(self, path, seed, *tags, size="1600x1200", frame=0):
        full = self.library / path
        full.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"mandelbrot=size={size}:start_scale={seed}:rate=5",
                        "-vf", f"select=eq(n\\,{frame})", "-frames:v", "1", "-q:v", "2", full], check=True)  # fmt: skip
        if tags:
            subprocess.run(["exiftool", "-q", "-n", "-overwrite_original", *tags, full], check=True)
        return full

    def shrink(self, source, path):
        """What a chat app does: smaller, more compressed, and no metadata."""
        full = self.library / path
        full.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", source, "-vf", "scale=iw/2:-2", "-q:v", "9", "-map_metadata", "-1", full], check=True)
        return full

    def test_finds_the_original_of_a_chat_copy(self):
        dated = "-DateTimeOriginal=2026:07:04 10:00:00"
        original = self.picture("mine/a.jpg", 3, *PHONE, dated)
        self.picture("mine/b.jpg", 0.4, *PHONE, dated)
        turned = self.picture("mine/turned.jpg", 1.2, *PHONE, dated, "-Orientation=6")
        self.scan()
        names = ["IMG-20260705-WA0001.jpg", "IMG-20260705-WA0002.jpg", "IMG-20260705-WA0003.jpg", "IMG-20270705-WA0001.jpg"]
        self.shrink(original, f"family/{names[0]}")
        self.shrink(turned, f"family/{names[1]}")
        self.picture(f"family/{names[2]}", 0.05, size="800x600")  # a different picture
        self.shrink(original, f"family/{names[3]}")  # sent a year later
        self.scan()
        self.assertIn("mine/a.jpg", self.issues(f"family/{names[0]}")["lookalike"])
        self.assertIn("mine/turned.jpg", self.issues(f"family/{names[1]}")["lookalike"])
        self.assertNotIn("lookalike", self.issues(f"family/{names[2]}"))
        self.assertNotIn("lookalike", self.issues(f"family/{names[3]}"))

        first = self.row(f"family/{names[0]}")["id"]
        file = next(f for f in web.listing(self.config, "new", "lookalike", "", 0)["files"] if f["id"] == first)
        self.assertEqual((file["copyOf"]["name"], file["exact"]), ("a.jpg", False))
        web.plan_aside(self.config, [first])
        self.assertEqual(web.not_a_copy(self.config, [first]), 1)
        self.photo("another.jpg")
        self.scan()  # compared again, because there is a newer file
        self.assertNotIn("lookalike", self.issues(f"family/{names[0]}"))
        self.assertEqual(web.listing(self.config, "planned", "", "", 0)["total"], 0)

    def test_original_that_arrives_after_the_copy(self):
        self.photo("old.jpg")
        self.scan()
        original = self.picture("later.jpg", 3, "-DateTimeOriginal=2026:07:04 10:00:00")
        hidden = original.rename(self.root / "later.jpg")
        self.shrink(hidden, "IMG-20260705-WA0001.jpg")
        self.scan()
        self.assertNotIn("lookalike", self.issues("IMG-20260705-WA0001.jpg"))
        hidden.rename(original)
        self.scan()
        self.assertIn("later.jpg", self.issues("IMG-20260705-WA0001.jpg")["lookalike"])

    def test_plain_pictures_are_never_matched(self):
        self.assertIsNone(copies.shrink(self.photo("grey.jpg", color="gray")))


class ForgetTests(Base):
    def open(self, app, path):
        app.open_library(str(path))
        while app.scanning:
            pass

    def test_removing_records_leaves_photos_and_other_folders_alone(self):
        self.photo("sub/a.jpg")
        self.photo("b.jpg")
        app = App(str(self.root / "data"), settle_seconds=0)
        self.open(app, self.library / "sub")
        self.open(app, self.library)
        paths = {each["path"]: each for each in app.libraries()}
        self.assertEqual({path: each["files"] for path, each in paths.items()}, {str(self.library): 2, str(self.library / "sub"): 1})
        data = Path(paths[str(self.library)]["data"])
        kept = data / "originals" / "1"
        kept.mkdir(parents=True)
        (kept / "1.jpg").write_bytes(b"untouched")
        app.forget(str(self.library))
        self.assertEqual([each["path"] for each in app.libraries()], [str(self.library / "sub")])
        self.assertEqual(len(list(data.glob("originals-kept-*/1/1.jpg"))), 1)
        # The other folder still finds its own records.
        again = App(str(self.root / "data"), str(self.library / "sub"), settle_seconds=0)
        self.assertEqual((web.summary(again)["counts"]["existing"]["total"], again.scope), (1, ""))
        app = again
        app.forget(str(self.library / "sub"))
        self.assertIsNone(app.config)
        self.assertIsNone(App(str(self.root / "data")).config)
        with self.assertRaises(ConfigError):
            app.forget("/nowhere")
        self.assertEqual(len(list(self.library.rglob("*.jpg"))), 2)

    def test_a_folder_inside_a_scanned_one_uses_the_whole_library(self):
        for path in ("sub/a.jpg", "sub/deep/c.jpg", "sub2/d.jpg", "b.jpg"):
            self.photo(path)
        app = App(str(self.root / "data"), settle_seconds=0)
        self.open(app, self.library / "sub")  # with records of its own, from an older version
        self.open(app, self.library)
        self.open(app, self.library / "sub")
        self.assertEqual((app.config.library, app.scope), (self.library, "sub"))
        found = web.summary(app)
        self.assertEqual((found["counts"]["existing"]["total"], found["folder"]), (2, str(self.library / "sub")))
        self.assertEqual(web.listing(app.config, "existing", "all", "", 0, scope="sub")["total"], 2)
        self.assertEqual(App(str(self.root / "data")).scope, "sub")  # remembered
        # Plans made in the folder's own records are not hidden.
        own = Config.create(str(self.library / "sub"), str(self.root / "data"))
        web.plan(own, [1], {"lat": 1, "lon": 2}, None)
        self.assertEqual(App(str(self.root / "data")).config.library, self.library / "sub")


if __name__ == "__main__":
    unittest.main()
