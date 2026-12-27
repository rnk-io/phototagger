"""End-to-end tests on made-up photos. Needs exiftool and ffmpeg."""

import base64
import hashlib
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path

from phototagger import db, scan, web
from phototagger.app import App
from phototagger.config import Config, ConfigError

PHONE = ["-GPSLatitude=37.71", "-GPSLatitudeRef=N", "-GPSLongitude=122.41", "-GPSLongitudeRef=W",
         "-GPSDateStamp=2026:07:04", "-Make=samsung", "-Model=SM-1"]  # fmt: skip


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.library = self.root / "Pictures"
        self.library.mkdir()
        self.config = Config.create(str(self.library), str(self.root / "data"), settle_seconds=0)
        self.shade = 0

    def photo(self, path, *tags, color=None):
        full = self.library / path
        full.parent.mkdir(parents=True, exist_ok=True)
        self.shade += 1
        color = color or f"0x{self.shade * 9:06x}"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color={color}:s=64x48",
                        "-frames:v", "1", full], check=True)  # fmt: skip
        if tags:
            subprocess.run(["exiftool", "-q", "-q", "-n", "-overwrite_original", *tags, full], check=True)
        return full

    def scan(self):
        return scan.scan(self.config)

    def row(self, path):
        con = db.connect(self.config.db_path)
        row = con.execute("SELECT * FROM files WHERE path = ?", (path,)).fetchone()
        con.close()
        return row

    def issues(self, path):
        con = db.connect(self.config.db_path)
        rows = con.execute("SELECT code, detail FROM issues JOIN files ON id = file_id WHERE path = ?", (path,))
        found = {row["code"]: row["detail"] for row in rows}
        con.close()
        return found


class ScanTests(Base):
    def test_first_scan_is_the_baseline_and_later_files_are_new(self):
        self.photo("a/old.jpg")
        self.assertTrue(self.scan().first_scan)
        self.photo("a/fresh.jpg")
        result = self.scan()
        self.assertEqual((result.added, result.first_scan), (1, False))
        self.assertEqual(self.row("a/old.jpg")["status"], "existing")
        self.assertEqual(self.row("a/fresh.jpg")["status"], "new")

    def test_a_stopped_first_scan_never_unlocks_photos(self):
        for i in range(3):
            self.photo(f"{i}.jpg")
        done = []
        with unittest.mock.patch.object(scan, "BATCH", 1):
            result = scan.scan(self.config, lambda *step: done.append(step), lambda: ("reading", 1, 3) in done)
        self.assertTrue(result.stopped)
        self.assertEqual((self.row("0.jpg")["status"], self.row("1.jpg")), ("existing", None))
        result = self.scan()  # picks up the rest
        self.assertEqual((result.first_scan, result.added, result.stopped), (True, 2, False))
        self.assertEqual({self.row(f"{i}.jpg")["status"] for i in range(3)}, {"existing"})
        self.photo("fresh.jpg")
        self.scan()
        self.assertEqual(self.row("fresh.jpg")["status"], "new")

    def test_stopping_while_looking_for_files_changes_nothing(self):
        self.photo("a.jpg")
        self.scan()
        (self.library / "a.jpg").unlink()
        self.photo("b.jpg")
        self.assertTrue(scan.scan(self.config, stopping=lambda: True).stopped)
        self.assertEqual((self.row("a.jpg")["gone"], self.row("b.jpg")), (0, None))

    def test_stopped_scan_still_recognizes_a_moved_photo_later(self):
        old = self.photo("a/old.jpg")
        self.scan()
        old.rename(self.library / "moved.jpg")
        reading = []
        scan.scan(self.config, lambda step, *_: reading.append(step), lambda: "reading" in reading)
        self.assertEqual(self.row("a/old.jpg")["gone"], 0)
        self.assertEqual(self.scan().moved, 1)
        self.assertEqual(self.row("moved.jpg")["status"], "existing")

    def test_rescan_everything_keeps_locks_and_plans(self):
        self.photo("old.jpg", *PHONE)
        self.scan()
        self.photo("fresh.jpg")
        self.scan()
        web.plan(self.config, [self.row("fresh.jpg")["id"]], {"lat": 1, "lon": 2}, None)
        con = db.connect(self.config.db_path)
        con.execute("UPDATE files SET camera = 'stale'")
        con.commit()
        con.close()
        self.scan()
        self.assertEqual(self.row("old.jpg")["camera"], "stale")
        result = scan.scan(self.config, everything=True)
        self.assertEqual((result.checked, result.added, result.changed), (2, 0, 0))
        self.assertNotEqual(self.row("old.jpg")["camera"], "stale")
        self.assertEqual((self.row("old.jpg")["status"], self.row("fresh.jpg")["status"]), ("existing", "new"))
        self.assertEqual(web.listing(self.config, "planned", "", "", 0)["files"][0]["plan"]["lat"], 1)

    def test_moved_and_edited_photos_keep_their_status(self):
        old = self.photo("a/old.jpg")
        self.scan()
        (self.library / "b").mkdir()
        old.rename(self.library / "b/renamed.jpg")
        self.assertEqual(self.scan().moved, 1)
        self.assertEqual(self.row("b/renamed.jpg")["status"], "existing")
        self.photo("b/renamed.jpg", "-DateTimeOriginal=2020:01:02 03:04:05")
        self.assertEqual(self.scan().changed, 1)
        self.assertEqual(self.row("b/renamed.jpg")["status"], "existing")
        self.assertEqual(self.row("b/renamed.jpg")["taken"], "2020-01-02 03:04:05")

    def test_unmounted_drive_changes_nothing(self):
        photo = self.photo("a/old.jpg")
        self.scan()
        photo.unlink()
        with self.assertRaises(scan.ScanError):
            self.scan()
        self.assertEqual(self.row("a/old.jpg")["gone"], 0)

    def test_deleted_photo_is_hidden_and_returns_with_its_status(self):
        self.photo("keep.jpg")
        photo = self.photo("a/old.jpg")
        self.scan()
        photo.rename(self.root / "aside.jpg")
        self.assertEqual(self.scan().gone, 1)
        (self.root / "aside.jpg").rename(photo)
        self.scan()
        self.assertEqual((self.row("a/old.jpg")["gone"], self.row("a/old.jpg")["status"]), (0, "existing"))

    def test_files_still_copying_wait(self):
        self.photo("old.jpg")
        self.scan()
        self.photo("fresh.jpg")
        slow = Config(self.config.library, self.config.data, settle_seconds=600)
        scan.scan(slow)  # old.jpg is also recent here, and must not be marked gone
        self.assertIsNone(self.row("fresh.jpg"))
        self.assertEqual(self.row("old.jpg")["gone"], 0)

    def test_skips_hidden_folders_links_and_syncthing_temp_files(self):
        photo = self.photo("a/real.jpg")
        for path in (".stversions/x.jpg", ".dtrash/x.jpg", "a/.syncthing.x.jpg"):
            (self.library / path).parent.mkdir(exist_ok=True)
            shutil.copy(photo, self.library / path)
        (self.library / "link.jpg").symlink_to(photo)
        self.assertEqual(self.scan().added, 1)

    def test_awkward_names(self):
        for name in ("-delete.jpg", "a=b #1.jpg", "નવું & 'x'.jpg"):
            self.photo("tmp.jpg", "-DateTimeOriginal=2020:01:02 03:04:05").rename(self.library / name)
        self.assertEqual(self.scan().added, 3)
        self.assertEqual(self.row("નવું & 'x'.jpg")["taken"], "2020-01-02 03:04:05")

    def test_never_changes_the_library(self):
        self.photo("a/one.jpg", *PHONE)
        self.photo("two.jpg")

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest())
                    for p in [self.library, *self.library.rglob("*")]}  # fmt: skip

        before = snapshot()
        self.scan()
        self.scan()
        web.thumbnail(self.config, self.row("two.jpg")["id"])
        self.assertEqual(before, snapshot())

    def test_data_folder_must_be_outside_the_library(self):
        for data in (self.library, self.library / "db"):
            with self.assertRaises(ConfigError):
                Config.create(str(self.library), str(data))


class RuleTests(Base):
    def test_complete_photo_has_no_issues(self):
        self.photo("2026/ok.jpg", *PHONE, "-DateTimeOriginal=2026:07:04 10:00:00")
        self.scan()
        self.assertEqual(self.issues("2026/ok.jpg"), {})
        row = self.row("2026/ok.jpg")
        self.assertEqual((row["place_trust"], row["camera"]), ("recorded", "samsung SM-1"))
        self.assertAlmostEqual(row["lon"], -122.41, places=4)

    def test_place_without_device_details_is_unconfirmed(self):
        self.photo("x.jpg", *PHONE[:4])
        self.scan()
        self.assertEqual(self.row("x.jpg")["place_trust"], "unconfirmed")

    def test_zero_coordinates_count_as_missing(self):
        self.photo("x.jpg", "-GPSLatitude=0", "-GPSLatitudeRef=N", "-GPSLongitude=0", "-GPSLongitudeRef=E")
        self.scan()
        self.assertIn("missing_place", self.issues("x.jpg"))

    def test_whatsapp_day_is_a_latest_day(self):
        name = "IMG-20260704-WA0001.jpg"
        self.photo(f"none/{name}")
        for folder, day in (("before", "2026:07:01"), ("nextday", "2026:07:05"), ("after", "2026:07:09")):
            self.photo(f"{folder}/{name}", f"-DateTimeOriginal={day} 10:00:00")
        self.scan()
        self.assertIn("that day or earlier", self.issues(f"none/{name}")["missing_date"])
        self.assertNotIn("after_sent", self.issues(f"before/{name}"))
        self.assertNotIn("after_sent", self.issues(f"nextday/{name}"))
        self.assertIn("after_sent", self.issues(f"after/{name}"))

    def test_folder_year(self):
        for folder in ("Trip 2019", "2018-2020", "DSC41"):
            self.photo(f"{folder}/x.jpg", "-DateTimeOriginal=2019:05:05 10:00:00")
        self.photo("Trip 2015/x.jpg", "-DateTimeOriginal=2019:05:05 10:00:00")
        self.scan()
        for folder in ("Trip 2019", "2018-2020", "DSC41"):
            self.assertNotIn("folder_year", self.issues(f"{folder}/x.jpg"))
        self.assertIn("folder_year", self.issues("Trip 2015/x.jpg"))

    def test_odd_date_format_is_read_but_flagged(self):
        photo = self.photo("x.jpg", "-DateTimeOriginal=2018:08:31 10:00:00")
        photo.write_bytes(photo.read_bytes().replace(b"2018:08:31", b"2018-08-31"))
        self.scan()
        self.assertEqual(self.row("x.jpg")["taken"], "2018-08-31 10:00:00")
        self.assertIn("odd_date", self.issues("x.jpg"))
        self.assertNotIn("missing_date", self.issues("x.jpg"))

    def test_exact_copy_points_at_the_first_one(self):
        photo = self.photo("a.jpg")
        self.scan()
        shutil.copy(photo, self.library / "b.jpg")
        self.scan()
        self.assertEqual(self.row("b.jpg")["status"], "new")
        self.assertIn("a.jpg", self.issues("b.jpg")["duplicate"])
        self.assertNotIn("duplicate", self.issues("a.jpg"))

    def test_video_date_and_place(self):
        self.photo("v.mp4", "-QuickTime:CreateDate=2026:07:04 10:00:00", "-Keys:GPSCoordinates=37.71 -122.41 10")
        self.photo("bare.mp4")
        self.scan()
        row = self.row("v.mp4")
        self.assertEqual((row["kind"], row["taken"]), ("video", "2026-07-04 10:00:00"))
        self.assertAlmostEqual(row["lon"], -122.41, places=4)
        self.assertEqual(set(self.issues("bare.mp4")), {"missing_date", "missing_place"})


class WebTests(Base):
    def serve(self, password=None, library=True):
        self.app = App(str(self.root / "data"), str(self.library) if library else None, settle_seconds=0)
        server = web.make_server(self.app, "127.0.0.1", 0, password)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def get(self, url, **headers):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers)) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, b""

    def test_lists_and_thumbnails(self):
        self.photo("old.jpg")
        self.scan()
        self.photo("trip/fresh.jpg")
        self.photo("trip/clip.mp4")
        self.scan()
        base = self.serve()
        files = json.loads(self.get(f"{base}/api/files?view=new&issue=missing_date")[1])["files"]
        self.assertEqual({f["name"] for f in files}, {"fresh.jpg", "clip.mp4"})
        for file in files:
            status, image = self.get(f"{base}/api/thumb/{file['id']}")
            self.assertEqual((status, image[:2]), (200, b"\xff\xd8"))
        counts = json.loads(self.get(f"{base}/api/summary")[1])["counts"]
        self.assertEqual((counts["new"]["total"], counts["existing"]["total"]), (2, 1))

    def test_photo_previews_work_without_ffmpeg(self):
        photo = self.photo("a.jpg")
        self.photo("b.mp4")
        self.scan()
        with unittest.mock.patch("shutil.which", return_value=None):
            self.assertEqual(web.thumbnail(self.config, self.row("a.jpg")["id"]), (photo.read_bytes(), "image/jpeg"))
            self.assertIsNone(web.thumbnail(self.config, self.row("b.mp4")["id"]))

    def post(self, url, body, **headers):
        request = urllib.request.Request(url, json.dumps(body).encode(), {"X-PhotoTagger": "1", **headers})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, None

    def test_paste_is_planned_and_files_stay_untouched(self):
        source = self.photo("trip/phone.jpg", *PHONE, "-DateTimeOriginal=2026:07:04 10:00:00")
        self.scan()
        first, second = self.photo("trip/one.jpg"), self.photo("trip/two.jpg")
        self.scan()
        before = [p.read_bytes() for p in (source, first, second)]
        ids = [self.row(f"trip/{n}.jpg")["id"] for n in ("phone", "one", "two")]
        base = self.serve()

        def plans():
            files = json.loads(self.get(f"{base}/api/files?view=planned")[1])["files"]
            return {f["name"]: f["plan"] for f in files}

        copy = {"file": ids[0]}
        self.assertEqual(self.post(f"{base}/api/plan", {"place": copy, "targets": ids}), (200, {"planned": 2}))
        self.scan()  # plans must survive a rescan
        self.assertEqual(plans()["one.jpg"]["placeFrom"], "trip/phone.jpg")
        self.assertIsNone(plans()["one.jpg"]["taken"])
        # Pasting a date later keeps the place.
        self.post(f"{base}/api/plan", {"date": copy, "targets": [ids[1]]})
        self.assertEqual(plans()["one.jpg"]["taken"], "2026-07-04 10:00:00")
        self.assertAlmostEqual(plans()["one.jpg"]["lon"], -122.41, places=4)
        # A place from the map replaces the earlier one.
        self.post(f"{base}/api/plan", {"place": {"lat": 1.5, "lon": 2.5}, "targets": [ids[2]]})
        self.assertEqual((plans()["two.jpg"]["lat"], plans()["two.jpg"]["placeFrom"]), (1.5, "the map"))
        self.assertEqual(self.post(f"{base}/api/unplan", {"targets": [ids[1]]}), (200, {"removed": 1}))
        self.assertEqual(json.loads(self.get(f"{base}/api/summary")[1])["planned"], 1)
        self.assertEqual(before, [p.read_bytes() for p in (source, first, second)])

    def test_bad_plans_are_refused(self):
        self.photo("b.jpg", *PHONE)
        self.scan()
        self.photo("a.jpg")
        self.scan()
        a, b = self.row("a.jpg")["id"], self.row("b.jpg")["id"]
        base = self.serve()
        for body in (
            {"targets": [b], "place": {"file": a}},  # nothing to copy
            {"targets": [a], "place": {"lat": 91, "lon": 0}},
            {"targets": [a], "place": {"lat": float("nan"), "lon": 0}},
            {"targets": [a]},
            {"place": {"file": b}},
        ):
            self.assertEqual(self.post(f"{base}/api/plan", body)[0], 400, body)
        good = {"targets": [a], "place": {"file": b}}
        self.assertEqual(self.post(f"{base}/api/plan", good, **{"X-PhotoTagger": "0"})[0], 403)

    def test_choosing_a_folder_scans_and_is_remembered(self):
        self.photo("a.jpg", *PHONE)
        base = self.serve(library=False)
        self.assertIsNone(json.loads(self.get(f"{base}/api/summary")[1])["library"])
        self.assertEqual(self.get(f"{base}/api/files")[0], 409)
        listed = json.loads(self.get(f"{base}/api/folders?path={self.root}")[1])
        self.assertIn("Pictures", listed["folders"])
        self.assertEqual(self.post(f"{base}/api/library", {"path": str(self.root / "missing")})[0], 400)
        self.assertEqual(self.post(f"{base}/api/library", {"path": str(self.root)})[0], 400)  # holds the app's data
        self.assertEqual(self.post(f"{base}/api/library", {"path": str(self.library)})[0], 200)
        deadline = time.time() + 20
        while self.app.scanning and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(json.loads(self.get(f"{base}/api/summary")[1])["counts"]["existing"]["total"], 1)
        self.assertEqual(len(json.loads(self.get(f"{base}/api/places")[1])["places"]), 1)
        self.assertEqual(App(str(self.root / "data")).config.library, self.library)

    def test_first_scan_waits_for_the_user(self):
        self.photo("a.jpg")
        app = App(str(self.root / "data"), str(self.library), settle_seconds=0)
        self.assertFalse(app.start_scan(automatic=True))
        self.assertIsNone(self.row("a.jpg"))
        self.scan()
        self.assertTrue(app.start_scan(automatic=True))
        while app.scanning:
            time.sleep(0.02)

    def test_stop_and_scan_again_from_the_page(self):
        self.photo("a.jpg")
        base = self.serve()
        reached, go = threading.Event(), threading.Event()
        real = scan.metadata.read_batch

        def slow(paths):
            reached.set()
            go.wait(10)
            return real(paths)

        def wait():
            deadline = time.time() + 20
            while self.app.scanning and time.time() < deadline:
                time.sleep(0.02)
            return json.loads(self.get(f"{base}/api/summary")[1])

        self.photo("b.jpg")
        with unittest.mock.patch.object(scan, "BATCH", 1), unittest.mock.patch.object(scan.metadata, "read_batch", slow):
            self.post(f"{base}/api/scan", {})
            self.assertTrue(reached.wait(10))
            self.assertTrue(self.post(f"{base}/api/stop", {})[1]["stopping"])
            now = json.loads(self.get(f"{base}/api/summary")[1])
            self.assertEqual((now["stopping"], now["scan"]["step"], now["scan"]["total"]), (True, "reading", 2))
            go.set()
            after = wait()
        self.assertEqual((after["stopped"], after["baseline"], after["counts"]["existing"]["total"]), (True, None, 1))
        self.assertFalse(self.app.start_scan(automatic=True))  # the hourly scan respects the stop
        self.assertTrue(self.post(f"{base}/api/scan", {})[1]["started"])
        after = wait()
        self.assertEqual((after["stopped"], after["counts"]["existing"]["total"]), (False, 2))
        self.assertFalse(self.post(f"{base}/api/stop", {})[1]["stopping"])

    def test_each_library_keeps_its_own_database(self):
        self.photo("a.jpg")
        self.scan()
        other = self.root / "Other"
        other.mkdir()
        second = Config.create(str(other), str(self.root / "data"))
        self.assertNotEqual(second.db_path, self.config.db_path)
        self.assertEqual(Config.create(str(self.library), str(self.root / "data")).db_path, self.config.db_path)

    def test_plans_from_version_0_1_are_kept(self):
        self.photo("a.jpg")
        self.scan()
        con = db.connect(self.config.db_path)
        con.executescript(
            "CREATE TABLE plans (file_id INTEGER PRIMARY KEY, lat REAL NOT NULL, lon REAL NOT NULL, "
            "source TEXT NOT NULL, created TEXT NOT NULL); INSERT INTO plans SELECT id, 1, 2, 'x.jpg', 'now' FROM files;"
        )
        con.close()
        con = db.connect(self.config.db_path)
        self.assertEqual(tuple(con.execute("SELECT lat, lon, place_from, taken FROM planned").fetchone()), (1, 2, "x.jpg", None))
        con.close()

    def test_plans_from_version_0_5_get_their_source_photo(self):
        self.photo("from.jpg", *PHONE)
        self.scan()
        self.photo("to.jpg")
        self.scan()
        source, target = self.row("from.jpg")["id"], self.row("to.jpg")["id"]
        web.plan(self.config, [target], {"file": source}, None)
        con = db.connect(self.config.db_path)
        for table in ("planned", "suggestions"):
            for column in ("place_source", "date_source"):
                con.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        con.commit()
        con.close()
        plan = web.listing(self.config, "planned", "", "", 0)["files"][0]["plan"]
        self.assertEqual([s["id"] for s in plan["placeSources"]], [source])
        self.scan()

    def test_previews_are_upright(self):
        photo = self.photo("tall.jpg", "-Orientation=6")
        self.scan()
        image, _ = web.thumbnail(self.config, self.row("tall.jpg")["id"])
        out = self.root / "thumb.jpg"
        out.write_bytes(image)
        info = json.loads(subprocess.run(["exiftool", "-n", "-json", "-ImageWidth", "-ImageHeight", "-Orientation", out],
                                         capture_output=True, check=True).stdout)[0]  # fmt: skip
        sideways = info.get("Orientation", 1) in (5, 6, 7, 8)
        self.assertTrue((info["ImageHeight"] > info["ImageWidth"]) != sideways, (info, photo))

    def test_search_and_every_file(self):
        self.photo("Lake Trip/a.jpg", *PHONE, "-DateTimeOriginal=2026:07:04 10:00:00")
        self.photo("City/b.jpg")
        self.scan()
        base = self.serve()

        def names(query):
            return [f["name"] for f in json.loads(self.get(f"{base}/api/files?view=existing&{query}")[1])["files"]]

        self.assertEqual(names(""), ["b.jpg"])
        self.assertEqual(names("issue=all"), ["b.jpg", "a.jpg"])
        self.assertEqual(names("issue=all&q=lake"), ["a.jpg"])
        self.assertEqual(names("issue=all&q=%25"), [])

    def test_videos_only(self):
        self.photo("a.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x48:d=1", self.library / "b.mp4"], check=True)
        self.scan()
        base = self.serve()
        found = json.loads(self.get(f"{base}/api/files?view=existing&issue=missing_place&videos=1")[1])["files"]
        self.assertEqual([f["name"] for f in found], ["b.mp4"])
        for query, total in (("", 2), ("?videos=1", 1)):
            counts = json.loads(self.get(f"{base}/api/summary{query}")[1])["counts"]["existing"]
            self.assertEqual((counts["total"], counts["flagged"]), (total, total))

    def test_access_rules(self):
        base = self.serve()
        self.assertEqual(self.get(f"{base}/", Host="evil.example")[0], 403)
        self.assertEqual(self.get(f"{base}/../config.py")[0], 404)
        with self.assertRaises(ValueError):
            web.make_server(App(str(self.root / "data")), "0.0.0.0", 0)
        locked = self.serve("secret")
        self.assertEqual(self.get(f"{locked}/api/summary")[0], 401)
        good = "Basic " + base64.b64encode(b"me:secret").decode()
        self.assertEqual(self.get(f"{locked}/", Authorization=good)[0], 200)


if __name__ == "__main__":
    unittest.main()
