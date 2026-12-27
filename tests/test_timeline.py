"""Tests for Google Timeline exports. All places and times are made up."""

import json
import stat
import unittest
import unittest.mock
from datetime import datetime

from phototagger import suggest, timeline, web, zones
from phototagger.app import App
from phototagger.config import ConfigError
from phototagger.suggest import FAIR, STRONG, WEAK, DateGuess, PlaceGuess, Record
from tests.test_phototagger import PHONE, Base

ANDROID = {
    "semanticSegments": [
        {"startTime": "2026-07-20T10:00:00.000+05:30", "endTime": "2026-07-20T12:00:00.000+05:30",
         "visit": {"topCandidate": {"placeLocation": {"latLng": "19.076°, 72.8777°"}}}},
        {"startTime": "2026-07-20T12:00:00.000+05:30", "endTime": "2026-07-20T14:00:00.000+05:30",
         "timelinePath": [{"point": "19.1°, 73.1°", "time": "2026-07-20T12:40:00.000+05:30"}]},
        {"startTime": "2026-07-22T08:00:00.000-07:00", "endTime": "2026-07-22T09:00:00.000-07:00",
         "activity": {"start": {"latLng": "37.7°, -122.4°"}, "end": {"latLng": "37.8°, -122.3°"}}},
    ],
    "rawSignals": [
        {"position": {"LatLng": "37.5°, -122.0°", "accuracyMeters": 12, "timestamp": "2026-07-23T10:00:00.000-07:00"}},
        {"position": {"LatLng": "1.0°, 1.0°", "accuracyMeters": 5000, "timestamp": "2026-07-23T10:05:00.000-07:00"}},
        {"wifiScan": {}},
    ],
}  # fmt: skip
IPHONE = [
    {"startTime": "2026-07-20T10:00:00.000+05:30", "endTime": "2026-07-20T12:00:00.000+05:30",
     "visit": {"topCandidate": {"placeLocation": "geo:19.076,72.8777"}}},
    {"startTime": "2026-07-20T12:00:00.000+05:30", "endTime": "2026-07-20T14:00:00.000+05:30",
     "timelinePath": [{"point": "geo:19.1,73.1", "durationMinutesOffsetFromStartTime": "40"}]},
]  # fmt: skip
RECORDS = {"locations": [{"latitudeE7": 377000000, "longitudeE7": -1224000000, "timestamp": "2019-05-05T17:00:00Z", "accuracy": 20},
                         {"latitudeE7": 377000000, "longitudeE7": 3070967296, "timestampMs": "1557079200000"}]}  # fmt: skip
MONTH = {"timelineObjects": [{"placeVisit": {"location": {"latitudeE7": 377000000, "longitudeE7": -1224000000},
                                             "duration": {"startTimestamp": "2019-05-05T17:00:00Z", "endTimestamp": "2019-05-05T19:00:00Z"}}}]}  # fmt: skip


class TimelineTests(Base):
    def load(self, data):
        export = self.root / "export.json"
        export.write_text(json.dumps(data))
        path = self.root / "timeline.db"
        count = timeline.load(export, path)
        self.history = timeline.Timeline(path)
        self.addCleanup(self.history.close)
        return count

    def guess(self, when, day_only=False, kind="photo", level=STRONG):
        taken = datetime.fromisoformat(when)
        return suggest.guess_from_phone(self.history, Record(1, "x.jpg", kind, taken), DateGuess(taken, level, "", day_only))

    def test_photo_times_are_local_wherever_the_phone_was(self):
        with unittest.mock.patch.object(zones, "here", return_value="America/Los_Angeles"):
            for data in (ANDROID, IPHONE):
                self.load(data)
                found = self.guess("2026-07-20 10:15:00")
                self.assertEqual((found.level, found.lat, found.lon), (STRONG, 19.076, 72.8777))
                self.assertIn("at this place", found.reason)
                found = self.guess("2026-07-20 12:50:00")
                self.assertEqual((found.level, found.lat), (STRONG, 19.1))
                self.assertIn("within 10 min", found.reason)

    def test_gaps_days_and_rough_fixes(self):
        self.load(ANDROID)
        self.assertEqual(self.guess("2026-07-23 10:05:00").lat, 37.5)  # not the fix that is off by 5 km
        self.assertEqual(self.guess("2026-07-22 11:00:00").level, WEAK)  # two hours after the last fix, next one a day later
        self.assertIsNone(self.guess("2026-07-22 18:00:00"))
        self.assertIsNone(self.guess("2020-01-01 10:00:00"))
        found = self.guess("2026-07-20 12:00:00", day_only=True)
        self.assertEqual((found.level, found.lat), (FAIR, 19.076))
        self.assertEqual(self.guess("2026-07-20 04:45:00", kind="video").level, FAIR)  # a UTC time, so only the day counts
        self.assertEqual(self.guess("2026-07-20 12:00:00", day_only=True, level=WEAK).level, WEAK)

    def test_old_takeout_formats(self):
        self.load(RECORDS)
        self.assertEqual(self.guess("2019-05-05 11:00:00").lon, -122.4)  # the second one had wrapped around
        self.load(MONTH)
        self.assertIn("at this place", self.guess("2019-05-05 11:00:00").reason)

    def test_other_files_are_refused(self):
        for data in ({"a": 1}, [], [1, 2], "x", {"semanticSegments": [{"visit": 3}]}):
            with self.subTest(data), self.assertRaises(ValueError):
                self.load(data)

    def test_weighing_photos_against_the_phone(self):
        here, there = (37.7, -122.4), (40.0, -105.0)
        photos, phone = lambda level, at=here: PlaceGuess(*at, level, "P", [5]), lambda level, at=here: PlaceGuess(*at, level, "T", [])
        self.assertEqual(suggest.combine(None, phone(STRONG)).reason, "T")
        self.assertEqual(suggest.combine(photos(FAIR), None).reason, "P")
        agreed = suggest.combine(photos(FAIR), phone(STRONG))
        self.assertEqual((agreed.level, agreed.sources), (STRONG, [5]))
        self.assertEqual(suggest.combine(photos(WEAK), phone(WEAK)).level, FAIR)
        clash = suggest.combine(photos(STRONG, there), phone(FAIR))
        self.assertEqual((clash.level, clash.lat), (WEAK, there[0]))
        self.assertIn("phone was somewhere else", clash.reason)
        self.assertEqual(suggest.combine(photos(WEAK, there), phone(STRONG)).level, STRONG)

    def test_import_and_remove_in_the_app(self):
        self.photo("before.jpg", *PHONE, "-DateTimeOriginal=2026:03:01 10:00:00")
        self.photo("20260720_101500.jpg", "-DateTimeOriginal=2026:07:20 10:15:00")
        self.scan()
        app = App(str(self.root / "data"), str(self.library))
        export = self.root / "Timeline.json"
        export.write_text(json.dumps(ANDROID))

        def send(extra=0):
            with open(export, "rb") as handle:
                return app.import_timeline(handle, export.stat().st_size + extra)

        self.assertGreater(send(), 4)
        self.scan()  # a scan keeps using it
        file = web.listing(self.config, "existing", "suggested", "", 0)["files"][0]
        self.assertEqual((file["name"], file["hints"]["place"]["level"], file["hints"]["place"]["sources"]), ("20260720_101500.jpg", "strong", []))
        self.assertEqual(web.plan_suggestions(self.config, [file["id"]]), 1)
        web.unplan(self.config, [file["id"]])
        self.assertEqual((web.summary(app)["timeline"]["first"], app.scanning), ("2026-07-20", False))
        stored = self.root / "data" / "timeline.db"
        self.assertEqual(stat.S_IMODE(stored.stat().st_mode), 0o600)
        with self.assertRaises(ConfigError):
            send(extra=5)
        self.assertEqual((app.scanning, list(stored.parent.glob("timeline-upload*"))), (False, []))
        app.forget_timeline()
        self.assertEqual((stored.exists(), web.summary(app)["counts"]["existing"]["suggested"]), (False, 0))

    def test_hand_set_places_far_from_the_phone_are_flagged_and_fixed(self):
        near = ("-GPSLatitude=19.08", "-GPSLatitudeRef=N", "-GPSLongitude=72.88", "-GPSLongitudeRef=E")
        self.photo("near.jpg", *near, "-DateTimeOriginal=2026:07:20 10:10:00")
        self.photo("byhand.jpg", *PHONE[:4], "-DateTimeOriginal=2026:07:20 10:20:00")
        self.photo("recorded.jpg", *PHONE, "-GPSAltitude=5", "-DateTimeOriginal=2026:07:20 10:30:00")
        self.photo("later.jpg", "-DateTimeOriginal=2026:07:21 12:00:00")
        app = App(str(self.root / "data"), str(self.library))
        self.scan()
        export = self.root / "Timeline.json"
        export.write_text(json.dumps(ANDROID))
        with open(export, "rb") as handle:
            app.import_timeline(handle, export.stat().st_size)
        self.assertIn("km from this place", self.issues("byhand.jpg")["far_from_phone"])
        for name in ("near.jpg", "recorded.jpg"):
            self.assertNotIn("far_from_phone", self.issues(name))
        found = web.day(app, "2026-07-20")
        self.assertEqual([(f["name"], f["phone"]["far"]) for f in found["files"]], [("near.jpg", False), ("byhand.jpg", True), ("recorded.jpg", True)])
        self.assertEqual((found["next"], found["nextOdd"], found["previous"]), ("2026-07-21", None, None))
        self.assertEqual(found["track"]["stays"][0]["from"], "2026-07-20 10:00")  # as clocks there showed it
        self.assertEqual(web.day(app, "")["previousOdd"], "2026-07-20")
        target = self.row("byhand.jpg")["id"]
        self.assertTrue(web.around(app, target)["phone"]["visit"])
        self.assertEqual(web.plan_phone(app, [target, self.row("later.jpg")["id"]]), {"planned": 1, "skipped": 1})
        [file] = web.described(self.config, [target])
        self.assertEqual((file["plan"]["lat"], file["plan"]["placeFrom"]), (19.076, "your phone (Google Timeline)"))
        with self.assertRaises(ValueError):
            web.plan_phone(app, [self.row("later.jpg")["id"]])

    def test_many_time_zones_at_once(self):
        places = [(37.7, -122.4), (19.0, 72.8), (40.0, -105.0)]
        self.assertEqual(zones.many(places), [zones.at(*place) for place in places])


if __name__ == "__main__":
    unittest.main()
