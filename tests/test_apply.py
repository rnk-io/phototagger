"""Tests for writing to photos, on made-up files only."""

import json
import struct
import subprocess
import time
import unittest
import unittest.mock

from phototagger import apply, db, metadata, scan, web, zones
from phototagger.app import App
from tests.test_phototagger import PHONE, Base


def tags(path, *names):
    command = ["exiftool", "-json", "-n", *names, path]
    return json.loads(subprocess.run(command, capture_output=True, check=True).stdout)[0]


class ApplyTests(Base):
    def setUp(self):
        super().setUp()
        self.old = self.photo("old.jpg", *PHONE, "-DateTimeOriginal=2026:07:04 10:00:00")
        self.scan()

    def ids(self, *paths):
        return [self.row(path)["id"] for path in paths]

    def plan(self, *paths, place=(-33.86, 151.21), date=False):
        source = self.ids("old.jpg")[0]
        web.plan(self.config, self.ids(*paths), place and {"lat": place[0], "lon": place[1]}, {"file": source} if date else None)

    def apply(self, *paths):
        return apply.apply(self.config, self.ids(*paths))

    def planned(self):
        con = db.connect(self.config.db_path)
        rows = {row["path"]: dict(row) for row in con.execute("SELECT path, p.* FROM planned p JOIN files ON id = file_id")}
        con.close()
        return rows

    def leftovers(self):
        return [p for p in self.library.rglob("*") if p.name.startswith(".")] + list(self.config.data.rglob("*.edited*"))

    def test_place_and_date_are_written_then_undone_exactly(self):
        photo = self.photo("2026/new.jpg", "-GPSAltitude=900", "-OffsetTimeOriginal=+09:00")
        before, mode = photo.read_bytes(), photo.stat().st_mode
        self.scan()
        modified = photo.stat().st_mtime_ns
        self.plan("2026/new.jpg", date=True)
        self.assertEqual(self.apply("2026/new.jpg"), {"action": "apply", "written": 1, "skipped": []})
        found = tags(photo, "-Composite:GPSLatitude", "-Composite:GPSLongitude", "-DateTimeOriginal", "-GPSAltitude",
                     "-OffsetTimeOriginal", "-TagsList")  # fmt: skip
        self.assertAlmostEqual(found["GPSLatitude"], -33.86, places=5)
        self.assertAlmostEqual(found["GPSLongitude"], 151.21, places=5)
        self.assertEqual(found["DateTimeOriginal"], "2026:07:04 10:00:00")
        self.assertEqual(found["TagsList"], ["Inferred/Place", "Inferred/Date"])
        self.assertNotIn("GPSAltitude", found)
        self.assertNotIn("OffsetTimeOriginal", found)
        self.assertGreater(photo.stat().st_mtime_ns, modified)  # the backup script relies on this
        self.assertEqual(photo.stat().st_mode, mode)
        self.assertEqual((self.planned(), self.issues("2026/new.jpg"), self.leftovers()), ({}, {}, []))
        result = self.scan()  # our own edit is not a surprise to the next scan
        self.assertEqual((result.changed, result.added), (0, 0))

        batch = web.history(self.config)[0]["id"]
        self.assertEqual(apply.undo(self.config, batch)["written"], 1)
        self.assertEqual(photo.read_bytes(), before)
        self.assertEqual(self.planned()["2026/new.jpg"]["lat"], -33.86)
        self.assertEqual(apply.undo(self.config, batch)["written"], 0)

    def test_existing_photos_can_be_changed_too(self):
        before, ids = self.old.read_bytes(), self.ids("old.jpg")
        self.plan("old.jpg")
        found = web.summary(App(str(self.root / "data"), str(self.library)))
        self.assertEqual((found["ready"], found["readyExisting"]), (ids, 1))
        self.assertEqual(self.apply("old.jpg")["written"], 1)
        self.assertNotEqual(self.old.read_bytes(), before)
        self.assertEqual(apply.undo(self.config, web.history(self.config)[0]["id"])["written"], 1)
        self.assertEqual((self.old.read_bytes(), list(self.planned())), (before, ["old.jpg"]))

    def test_plans_that_older_versions_could_not_write_are_dropped(self):
        self.photo("new.jpg")
        self.scan()
        for column, kept in (("", ["new.jpg"]), ("unlocked", ["new.jpg", "old.jpg"])):
            self.plan("old.jpg", "new.jpg")
            con = db.connect(self.config.db_path)
            if column:  # version 0.9.0
                con.execute("ALTER TABLE files ADD COLUMN unlocked INTEGER NOT NULL DEFAULT 0")
            con.execute("PRAGMA user_version = 0")
            con.commit()
            con.close()
            self.assertEqual(sorted(self.planned()), kept)

    def test_changed_file_is_left_alone(self):
        photo = self.photo("new.jpg")
        self.scan()
        self.plan("new.jpg")
        self.photo("new.jpg", "-Artist=someone else")
        before = photo.read_bytes()
        self.assertIn("changed since", self.apply("new.jpg")["skipped"][0]["reason"])
        self.assertEqual(photo.read_bytes(), before)
        self.assertIn("new.jpg", self.planned())

    def test_undo_leaves_later_edits_alone(self):
        photo = self.photo("new.jpg")
        self.scan()
        self.plan("new.jpg")
        self.apply("new.jpg")
        subprocess.run(["exiftool", "-q", "-overwrite_original", "-Artist=me", photo], check=True)
        before = photo.read_bytes()
        result = apply.undo(self.config, web.history(self.config)[0]["id"])
        self.assertIn("changed again", result["skipped"][0]["reason"])
        self.assertEqual(photo.read_bytes(), before)

    def test_undo_follows_a_moved_file(self):
        photo = self.photo("new.jpg")
        before = photo.read_bytes()
        self.scan()
        self.plan("new.jpg")
        self.apply("new.jpg")
        photo.rename(self.library / "moved.jpg")
        self.scan()
        self.assertEqual(apply.undo(self.config, web.history(self.config)[0]["id"])["written"], 1)
        self.assertEqual((self.library / "moved.jpg").read_bytes(), before)

    def test_failed_check_or_swap_leaves_everything_as_it_was(self):
        photo = self.photo("new.jpg")
        self.scan()
        self.plan("new.jpg")
        before = photo.read_bytes()
        faults = {
            "phototagger.apply._picture": {"side_effect": ["one", "two"]},
            "phototagger.apply.os.replace": {"side_effect": OSError("disk full")},
        }
        for name, fault in faults.items():
            with unittest.mock.patch(name, **fault):
                self.assertEqual(self.apply("new.jpg")["written"], 0, name)
            self.assertEqual(photo.read_bytes(), before)
            self.assertEqual(self.leftovers(), [])
            self.assertIn("new.jpg", self.planned())
        self.assertEqual(self.apply("new.jpg")["written"], 1)

    def test_recovers_from_a_crash(self):
        photo = self.photo("new.jpg")
        self.scan()
        self.plan("new.jpg")
        self.apply("new.jpg")
        con = db.connect(self.config.db_path)
        for sha, expected in ((None, "done"), ("never happened", None)):
            con.execute("UPDATE applied SET state = 'writing', after_sha = coalesce(?, after_sha)", (sha,))
            con.commit()
            apply.recover(con, self.config)
            row = con.execute("SELECT state FROM applied").fetchone()
            self.assertEqual(row and row["state"], expected)
        con.close()
        self.assertTrue(photo.exists())

    def test_keeps_existing_tags(self):
        photo = self.photo("new.jpg", "-HierarchicalSubject=People|Asha", "-Subject=Asha")
        self.scan()
        self.plan("new.jpg")
        self.apply("new.jpg")
        found = tags(photo, "-TagsList", "-Subject")
        self.assertEqual((found["TagsList"], found["Subject"]), (["People/Asha", "Inferred/Place"], "Asha"))

    def test_other_formats(self):
        for name in ("a.png", "b.tif", "c.webp", "d.mp4", "e.mov"):
            self.photo(name)
        self.photo("f.gif")
        names = ("a.png", "b.tif", "c.webp", "d.mp4", "e.mov", "f.gif")
        self.scan()
        self.plan(*names, date=True)
        result = self.apply(*names)
        self.assertEqual(result["written"], 5, result)
        self.assertEqual({s["path"] for s in result["skipped"]}, {"f.gif"})
        for name in names[:5]:
            self.assertAlmostEqual(self.row(name)["lon"], 151.21, places=4, msg=name)
            self.assertEqual(self.row(name)["taken"], "2026-07-04 10:00:00", name)

    def test_video_dates_are_written_with_their_time_zone(self):
        old = ["-api", "QuickTimeUTC=0", "-QuickTime:CreateDate=2001:01:01 00:00:00", "-UserData:DateTimeOriginal=2001:01:01 00:00:00"]
        video = self.photo("v.mp4", *old)
        before = video.read_bytes()
        self.scan()
        with unittest.mock.patch.object(zones, "at", return_value=None), unittest.mock.patch.object(zones, "here", return_value="America/Los_Angeles"):
            self.plan("v.mp4", place=None, date=True)
        self.assertEqual((self.planned()["v.mp4"]["zone"], self.planned()["v.mp4"]["zone_from"]), ("America/Los_Angeles", "computer"))
        with self.assertRaises(ValueError):
            web.set_zone(self.config, self.ids("v.mp4"), "Mars/Base")
        web.set_zone(self.config, self.ids("v.mp4"), "Asia/Kolkata")
        self.plan("v.mp4")  # planning a place later keeps the zone the user chose
        self.assertEqual(self.planned()["v.mp4"]["zone"], "Asia/Kolkata")
        self.assertEqual(self.apply("v.mp4")["written"], 1)
        found = tags(video, "-CreationDate", "-CreateDate", "-MediaCreateDate", "-TrackCreateDate", "-DateTimeOriginal")
        self.assertEqual(found["CreationDate"], "2026:07:04 10:00:00+05:30")
        self.assertEqual({found[name] for name in ("CreateDate", "MediaCreateDate", "TrackCreateDate")}, {"2026:07:04 04:30:00"})
        self.assertNotIn("DateTimeOriginal", found)
        self.assertEqual(self.row("v.mp4")["taken"], "2026-07-04 10:00:00")
        apply.undo(self.config, web.history(self.config)[0]["id"])
        self.assertEqual(video.read_bytes(), before)
        self.assertEqual(self.planned()["v.mp4"]["zone"], "Asia/Kolkata")

    def video(self, path):
        full = self.library / path
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x48:d=1", full], check=True)
        return full

    def test_formats_that_cannot_be_edited_get_an_xmp_file(self):
        for name in ("clip.avi", "clip.mpg", "clip.wmv"):
            with self.subTest(name):
                video, beside = self.video(name), self.library / f"{name}.xmp"
                before = video.read_bytes()
                self.scan()
                self.plan(name, place=(10.5, -76.25), date=True)
                self.assertEqual(self.apply(name)["skipped"], [])
                self.assertEqual(video.read_bytes(), before)
                self.assertRegex(tags(beside, "-XMP-exif:DateTimeOriginal")["DateTimeOriginal"], r"^2026:07:04 10:00:00[+-]\d\d:\d\d$")
                scan.scan(self.config, everything=True)  # and it is read back
                row = self.row(name)
                self.assertEqual((row["taken"], round(row["lat"], 4), round(row["lon"], 4)), ("2026-07-04 10:00:00", 10.5, -76.25))
                self.assertEqual(self.issues(name), {})
                self.assertEqual(apply.undo(self.config, web.history(self.config)[0]["id"])["written"], 1)
                self.assertEqual((beside.exists(), self.row(name)["lat"], video.read_bytes()), (False, None, before))
                self.assertEqual((list(self.planned()), self.leftovers()), ([name], []))
                web.unplan(self.config, self.ids(name))

    def test_an_xmp_file_that_was_there_keeps_its_values_and_comes_back(self):
        self.video("clip.avi")
        beside = self.library / "clip.avi.xmp"
        subprocess.run(["exiftool", "-q", "-XMP-xmp:Rating=4", "-XMP-dc:Description=Beach", "-XMP-digiKam:TagsList=Family", "-o", beside], check=True)
        before = beside.read_bytes()
        self.scan()
        self.plan("clip.avi")
        self.assertEqual(self.apply("clip.avi")["written"], 1)
        found = tags(beside, "-Rating", "-Description", "-TagsList")
        self.assertEqual((found["Rating"], found["Description"], found["TagsList"]), (4, "Beach", ["Family", "Inferred/Place"]))
        batch = web.history(self.config)[0]["id"]
        beside.write_bytes(beside.read_bytes() + b" ")
        self.assertEqual(apply.undo(self.config, batch)["written"], 0)  # edited since, so left alone
        beside.write_bytes(beside.read_bytes()[:-1])
        self.assertEqual(apply.undo(self.config, batch)["written"], 1)
        self.assertEqual(beside.read_bytes(), before)

    def test_recovers_from_a_crash_while_writing_an_xmp_file(self):
        self.video("clip.avi")
        self.scan()
        for step, made in (("_create", False), ("_store", True)):
            self.plan("clip.avi")
            with unittest.mock.patch.object(apply, step, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.apply("clip.avi")
            con = db.connect(self.config.db_path)
            if not made:  # as if the power went out before the clean-up
                con.execute("UPDATE applied SET state = 'writing'")
            con.commit()
            apply.recover(con, self.config)
            con.commit()
            self.assertEqual(con.execute("SELECT count(*) FROM applied WHERE state = 'writing'").fetchone()[0], 0)
            con.close()
            self.assertEqual((self.library / "clip.avi.xmp").exists(), made)

    def test_exact_copy_moves_out_and_comes_back(self):
        copy = self.library / "in" / "copy.jpg"
        copy.parent.mkdir()
        copy.write_bytes(self.old.read_bytes())
        self.scan()
        self.assertEqual(web.plan_aside(self.config, self.ids("in/copy.jpg", "old.jpg")), 1)  # never the original
        self.assertEqual(self.apply("in/copy.jpg")["written"], 1)
        self.assertEqual((copy.exists(), self.old.exists(), self.row("in/copy.jpg")["gone"]), (False, True, 1))
        self.scan()
        copy.parent.rmdir()
        batch = web.history(self.config)[0]["id"]
        self.assertEqual(apply.undo(self.config, batch)["written"], 1)
        self.assertEqual(copy.read_bytes(), self.old.read_bytes())
        self.assertEqual((self.row("in/copy.jpg")["gone"], self.row("in/copy.jpg")["status"]), (0, "new"))
        self.assertIn("duplicate", self.issues("in/copy.jpg"))
        self.assertEqual(self.leftovers(), [])

    def test_copy_stays_when_the_better_photo_is_gone_or_changed(self):
        copy = self.library / "copy.jpg"
        copy.write_bytes(self.old.read_bytes())
        self.scan()
        web.plan_aside(self.config, self.ids("copy.jpg"))
        data = self.old.read_bytes()
        self.old.write_bytes(data + b"x")
        self.assertIn("changed or is missing", self.apply("copy.jpg")["skipped"][0]["reason"])
        self.old.unlink()
        self.assertEqual(self.apply("copy.jpg")["written"], 0)
        self.assertTrue(copy.exists())

    def test_bringing_back_never_overwrites(self):
        copy = self.library / "copy.jpg"
        copy.write_bytes(self.old.read_bytes())
        self.scan()
        web.plan_aside(self.config, self.ids("copy.jpg"))
        self.apply("copy.jpg")
        copy.write_bytes(b"something else")
        self.assertIn("Another file", apply.undo(self.config, web.history(self.config)[0]["id"])["skipped"][0]["reason"])
        self.assertEqual(copy.read_bytes(), b"something else")

    def test_recovers_from_a_crash_while_moving_out(self):
        copy = self.library / "copy.jpg"
        copy.write_bytes(self.old.read_bytes())
        self.scan()
        web.plan_aside(self.config, self.ids("copy.jpg"))
        with unittest.mock.patch.object(apply, "_set_aside", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.apply("copy.jpg")
        self.assertFalse(copy.exists())
        con = db.connect(self.config.db_path)
        apply.recover(con, self.config)
        con.close()
        self.assertEqual(apply.undo(self.config, web.history(self.config)[0]["id"])["written"], 1)
        self.assertEqual(copy.read_bytes(), self.old.read_bytes())

    def test_runs_in_the_background_over_http(self):
        photo = self.photo("new.jpg")
        self.scan()
        self.plan("new.jpg")
        app = web.App(str(self.root / "data"), str(self.library), settle_seconds=0)
        self.assertEqual(web.summary(app)["ready"], self.ids("new.jpg"))
        app.start_write("apply", self.ids("new.jpg"))
        self.assertFalse(app.start_scan())
        deadline = time.time() + 20
        while app.writing and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(app.outcome["written"], 1)
        self.assertAlmostEqual(tags(photo, "-Composite:GPSLatitude")["GPSLatitude"], -33.86, places=5)

    def test_photo_whose_preview_was_cut_off(self):
        """Some editors leave a pointer to a preview they removed, and exiftool then refuses to write."""
        photo = self.photo("a.jpg", "-DateTimeOriginal=2026:03:01 10:00:00")
        photo.write_bytes(with_lost_preview(photo.read_bytes()))
        untouched = photo.read_bytes()
        maker_note = apply._exif(photo)["MakerNoteUnknown"]
        self.scan()
        [target] = self.ids("a.jpg")
        web.plan(self.config, [target], {"lat": 10.0, "lon": 20.25, "from": "map"}, None)
        result = apply.apply(self.config, [target])
        self.assertEqual((result["written"], result["skipped"]), (1, []))
        meta = metadata.read_batch([photo])[str(photo)]
        self.assertEqual((round(meta.lat, 4), round(meta.lon, 4), str(meta.taken)), (10.0, 20.25, "2026-11-05 10:20:30"))
        kept = apply._exif(photo)
        self.assertEqual((kept["Model"], kept["ISO"], kept["OffsetTime"]), ("Galaxy S25", 50, "+05:30"))
        self.assertTrue(kept["MakerNoteUnknown"])
        self.assertEqual(kept["MakerNoteUnknown"], maker_note)
        self.assertNotIn("OtherImageStart", kept)
        apply.undo(self.config, 1)
        self.assertEqual(photo.read_bytes(), untouched)

    def test_repair_that_would_lose_something_is_refused(self):
        photo = self.photo("a.jpg", "-DateTimeOriginal=2026:03:01 10:00:00")
        photo.write_bytes(with_lost_preview(photo.read_bytes()))
        untouched = photo.read_bytes()
        self.scan()
        [target] = self.ids("a.jpg")
        web.plan(self.config, [target], {"lat": 10.0, "lon": 20.25, "from": "map"}, None)
        with unittest.mock.patch.object(apply, "PREVIEW", set()):
            result = apply.apply(self.config, [target])
        self.assertIn("would change", result["skipped"][0]["reason"])
        self.assertEqual(photo.read_bytes(), untouched)

    def test_the_error_is_shown_rather_than_the_warning_before_it(self):
        photo = self.photo("a.jpg")
        photo.write_bytes(with_lost_preview(photo.read_bytes()))
        with self.assertRaises(apply.Damaged) as caught:
            apply._exiftool(["-GPS:GPSLatitude=1"], ["-overwrite_original", str(photo)])
        self.assertIn("Error reading OtherImageStart", str(caught.exception))
        self.assertNotIn("out of sequence", str(caught.exception))


MAKER_NOTE = "04000100070004000000303130310200040001000000002001001aa00400010000000d00000000b003000100000003000000"


def with_lost_preview(jpeg: bytes) -> bytes:
    """Give a JPEG unsorted EXIF entries that point to a preview beyond the end of the block."""

    def ifd(entries, at):
        data, table, extra = at + 2 + len(entries) * 12 + 4, struct.pack(">H", len(entries)), b""
        for tag, kind, value in entries:
            raw = value if isinstance(value, bytes) else struct.pack({3: ">H", 4: ">I"}[kind], value)
            size = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 10: 8}[kind]
            table += struct.pack(">HHI", tag, kind, len(raw) // size)
            if len(raw) > 4:
                table += struct.pack(">I", data + len(extra))
                extra += raw
            else:
                table += raw.ljust(4, b"\0")
        return table + bytes(4) + extra

    def main(pointer):
        return [(0x103, 3, 6), (0x201, 4, 914), (0x202, 4, 55462), (0x10F, 2, b"samsung\0"), (0x112, 3, 1),
                (0x110, 2, b"Galaxy S25\0"), (0x8769, 4, pointer), (0x128, 3, 2)]  # fmt: skip

    details = [(0x9000, 2, b"0220\0"), (0x8822, 3, 2), (0x9003, 2, b"2026:11:05 10:20:30\0"), (0x927C, 1, bytes.fromhex(MAKER_NOTE)),
               (0x9010, 2, b"+05:30\0"), (0x8827, 3, 50),
               (0x9201, 10, struct.pack(">ii", 5321, 1000)), (0x9202, 5, struct.pack(">II", 169, 100))]  # fmt: skip
    start = 8 + len(ifd(main(0), 8))
    block = b"Exif\0\0MM\0*\0\0\0\x08" + ifd(main(start), 8) + ifd(details, start)
    while jpeg[2:4] in (b"\xff\xe1", b"\xff\xe0"):  # drop the blocks that are there
        jpeg = jpeg[:2] + jpeg[4 + struct.unpack(">H", jpeg[4:6])[0] :]
    return jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(block) + 2) + block + jpeg[2:]


if __name__ == "__main__":
    unittest.main()
