"""Tests for suggestions. Most use plain records, so they need no files."""

import unittest
from datetime import datetime, timedelta

from phototagger import db, names, suggest, web
from phototagger.suggest import FAIR, STRONG, WEAK, DateGuess, Library, Record
from tests.test_phototagger import PHONE, Base

DAY = datetime(2026, 7, 4, 10)
HERE, FAR = (37.7, -122.4), (19.0, 72.8)


def shot(id, minutes=0, place=HERE, folder="A", **more):
    return Record(id, f"{folder}/{id}.jpg", taken=DAY + timedelta(minutes=minutes), lat=place[0], lon=place[1], **more)


def place(records, target, day_only=False):
    when = DateGuess(target.taken, STRONG, "", day_only) if target.taken else None
    return suggest.guess_place(Library([*records, target]), target, when)


class PlaceTests(unittest.TestCase):
    def target(self, **more):
        return Record(99, "Family/x.jpg", taken=DAY, **more)

    def test_close_in_time_is_strong(self):
        guess = place([shot(1, 20), shot(2, 40), shot(3, 60)], self.target())
        self.assertEqual((guess.level, guess.sources[0]), (STRONG, 1))
        self.assertIn("20 min", guess.reason)

    def test_one_or_two_photos_are_less_certain_and_it_says_so(self):
        one = place([shot(1, 20)], self.target())
        two = place([shot(1, 20), shot(2, 30)], self.target())
        self.assertEqual((one.level, two.level), (FAIR, FAIR))
        self.assertIn("only one photo", one.reason)
        self.assertIn("only two photos", two.reason)
        self.assertEqual(place([shot(1, 300)], self.target()).level, WEAK)

    def test_phone_recorded_place_wins_over_a_hand_set_one(self):
        records = [shot(1, 5, FAR), shot(2, 10, recorded=True), shot(3, 12)]
        self.assertEqual(place(records, self.target()).sources[0], 2)

    def test_day_only(self):
        same = [shot(i, i * 60) for i in range(1, 5)]
        self.assertEqual(place(same, self.target(), day_only=True).level, FAIR)
        mixed = same[:2] + [shot(8, 200, FAR), shot(9, 260, FAR)]
        self.assertEqual(place(mixed, self.target(), day_only=True).level, WEAK)

    def test_same_area_before_and_after(self):
        records = [shot(1, -26 * 60), shot(2, 26 * 60)]
        self.assertEqual(place(records, self.target()).level, FAIR)
        self.assertIsNone(place([records[0], shot(2, 26 * 60, FAR)], self.target()))
        self.assertIsNone(place(records[:1], self.target()))

    def test_further_apart_is_weak_and_folders_above_help(self):
        days = 24 * 60
        found = place([shot(1, -9 * days), shot(2, 12 * days)], self.target())
        self.assertEqual((found.level, found.sources), (suggest.WEAK, [1, 2]))
        self.assertIn("9 days before and 12 days after", found.reason)
        self.assertIsNone(place([shot(1, -40 * days), shot(2, 1 * days)], self.target()))
        # Two folders up at most, and never the library itself.
        trip = [shot(i, -900 * days - i, folder="Trip/day 1") for i in range(1, 4)]
        target = suggest.Record(99, "Trip/family/phone/x.jpg")
        self.assertIn("in Trip are", suggest.guess_place(suggest.Library([*trip, target]), target, None).reason)
        deep = suggest.Record(99, "Trip/a/b/c/x.jpg")
        self.assertIsNone(suggest.guess_place(suggest.Library([*trip, deep]), deep, None))

    def test_folder_supports_or_contradicts(self):
        near = [shot(i, 300 + i) for i in range(3)]
        agreeing = [shot(10 + i, 90000 + i, folder="Family") for i in range(3)]
        against = [shot(10 + i, 90000 + i, FAR, folder="Family") for i in range(3)]
        self.assertEqual(place(near + agreeing, self.target()).level, STRONG)
        self.assertEqual(place(near + against, self.target()).level, WEAK)
        self.assertEqual(place(agreeing, self.target()).level, FAIR)

    def test_placeholder_dates_are_not_evidence(self):
        stamped = [shot(i, 0, FAR, folder="Scans") for i in range(suggest.PLACEHOLDER)]
        self.assertIsNone(place(stamped, Record(999, "Family/x.jpg", taken=DAY + timedelta(minutes=5))))


class DateTests(unittest.TestCase):
    def guess(self, name, records=(), **more):
        target = Record(99, f"A/{name}", **more)
        return suggest.guess_date(Library([*records, target]), target)

    def test_filename(self):
        exact = self.guess("IMG_20260704_153012.jpg")
        self.assertEqual((str(exact.taken), exact.level, exact.day_only), ("2026-07-04 15:30:12", STRONG, False))
        self.assertEqual(str(self.guess("20260704.jpg").taken), "2026-07-04 12:00:00")

    def test_filename_formats(self):
        exact = {"20260704_153012.jpg", "IMG_20260704_153012345.jpg", "2026-07-04 15.30.12.jpg", "Screenshot_20260704-153012.png",
                 "20260704_153012(1).jpg", "2026-07-04 at 15.30.12.png"}  # fmt: skip
        for name in exact:
            self.assertEqual(names.named_time(name), (datetime(2026, 7, 4, 15, 30, 12), True), name)
        for name in ("PXL_20260704_223012345.jpg", "IMG_20260704.jpg", "20260704_999999.jpg"):
            self.assertEqual(names.named_time(name), (datetime(2026, 7, 4, 12), False), name)
        for name in ("IMG_1234.JPG", "20269999_101010.jpg", "photo.jpg"):
            self.assertIsNone(names.named_time(name), name)
        chats = {"IMG-20260704-WA0001.jpg": "WhatsApp", "WhatsApp Image 2026-07-04 at 15.30.12.jpeg": "WhatsApp",
                 "signal-2026-07-04-15-30-12-123.jpg": "Signal", "photo_2026-07-04_15-30-12.jpg": "Telegram"}  # fmt: skip
        for name, app in chats.items():
            self.assertEqual((names.sent(name), names.named_time(name)), ((DAY.date(), app), None), name)

    def test_whatsapp(self):
        name = "IMG-20260705-WA0001.jpg"
        alone = self.guess(name)
        self.assertEqual((str(alone.taken), alone.level), ("2026-07-05 12:00:00", WEAK))
        self.assertEqual(self.guess(name, [shot(1, 24 * 60)]).level, FAIR)
        earlier = self.guess(name, [shot(1)])
        self.assertEqual((str(earlier.taken), earlier.level), ("2026-07-04 12:00:00", WEAK))

    def test_folder(self):
        self.assertEqual(self.guess("DSC1.jpg", [shot(1), shot(2, 60)]).level, FAIR)
        self.assertEqual(self.guess("DSC1.jpg", [shot(1), shot(2, 2 * 1440), shot(3, 9)]).level, WEAK)
        self.assertIsNone(self.guess("DSC1.jpg", [shot(1), shot(2, 9 * 1440)]))
        self.assertIsNone(self.guess("DSC1.jpg"))


class AppTests(Base):
    def test_nearest_photos_are_offered_when_nothing_is_sure(self):
        self.photo("old/before.jpg", *PHONE, "-DateTimeOriginal=2026:03:01 10:00:00")
        self.photo("old/after.jpg", "-GPSLatitude=10", "-GPSLatitudeRef=N", "-GPSLongitude=76", "-GPSLongitudeRef=E", "-DateTimeOriginal=2026:09:01 10:00:00")
        self.photo("2026/20260720_101500.jpg", "-DateTimeOriginal=2026:07:20 10:15:00")
        self.scan()
        file = web.listing(self.config, "existing", "missing_place", "", 0)["files"][0]
        self.assertEqual((file["hints"], [(f["name"], f["side"]) for f in file["near"]["files"]]),
                         ({}, [("before.jpg", "141 days before"), ("after.jpg", "43 days after")]))  # fmt: skip
        self.assertGreater(file["near"]["km"], 10000)

    def test_suggestions_follow_scans_and_can_be_planned(self):
        for i in range(3):
            self.photo(f"mine/{i}.jpg", *PHONE, f"-DateTimeOriginal=2026:07:04 10:0{i}:00")
        self.scan()
        self.photo("family/IMG_20260704_101000.jpg")
        self.scan()
        app = web.App(str(self.root / "data"), str(self.library))
        counts = web.summary(app)["counts"]["new"]
        self.assertEqual((counts["suggested"], counts["strong"]), (1, 1))
        file = web.listing(self.config, "new", "strong", "", 0)["files"][0]
        self.assertEqual(file["hints"]["date"]["taken"], "2026-07-04 10:10:00")
        self.assertAlmostEqual(file["hints"]["place"]["lon"], -122.41, places=4)

        # A place chosen by hand is kept, and only the date comes from the suggestion.
        web.plan(self.config, [file["id"]], {"lat": 1, "lon": 2}, None)
        self.assertEqual(web.plan_suggestions(self.config, [file["id"]]), 1)
        file = web.listing(self.config, "planned", "", "", 0)["files"][0]
        self.assertEqual((file["plan"]["lat"], file["plan"]["placeFrom"]), (1, "the map"))
        self.assertIn("filename", file["plan"]["takenFrom"])
        self.assertEqual(file["hints"], {})
        self.assertEqual(web.summary(app)["counts"]["new"]["suggested"], 0)
        self.assertEqual(web.plan_suggestions(self.config, [self.row("mine/0.jpg")["id"]]), 0)

    def test_doubtful_dates_get_a_correction(self):
        for i in range(2):
            self.photo(f"Trip 2015/{i}.jpg", f"-DateTimeOriginal=2015:05:05 1{i}:00:00")
        dates = {
            "a/20260704_153012.jpg": "2020:01:01 10:00:00",  # disagrees
            "a/20260705_153012.jpg": "2026:07:05 18:30:12",  # another time zone
            "a/20260706_153012.jpg": "2026:07:06 12:00:00",  # placeholder time
            "Trip 2015/20190505_100000.jpg": "2019:05:05 10:00:00",  # the filename confirms it
            "Trip 2015/wrong.jpg": "2019:05:05 10:00:00",
        }
        for path, taken in dates.items():
            self.photo(path, f"-DateTimeOriginal={taken}")
        self.scan()
        con = db.connect(self.config.db_path)
        found = {row["path"]: row["taken"] for row in con.execute("SELECT f.path, s.taken FROM suggestions s JOIN files f ON id = file_id WHERE s.taken IS NOT NULL")}
        con.close()
        self.assertEqual(found, {
            "a/20260704_153012.jpg": "2026-07-04 15:30:12",
            "a/20260706_153012.jpg": "2026-07-06 15:30:12",
            "Trip 2015/wrong.jpg": "2015-05-05 12:00:00",
        })  # fmt: skip
        self.assertIn("name_date", self.issues("a/20260704_153012.jpg"))
        self.assertNotIn("name_date", self.issues("a/20260705_153012.jpg"))
        self.assertNotIn("folder_year", self.issues("Trip 2015/20190505_100000.jpg"))
        self.assertIn("folder_year", self.issues("Trip 2015/wrong.jpg"))

    def test_sources_and_candidates(self):
        for i in range(3):
            self.photo(f"mine/{i}.jpg", *PHONE, f"-DateTimeOriginal=2026:07:04 1{i}:00:00")
        self.photo("other/far.jpg", *PHONE, "-DateTimeOriginal=2020:01:01 10:00:00")
        self.photo("other/old.jpg", "-DateTimeOriginal=2010:01:01 10:00:00")
        self.scan()
        self.photo("family/IMG_20260704_111000.jpg")
        self.photo("other/unknown.jpg")
        self.scan()
        target, unknown = (self.row(p)["id"] for p in ("family/IMG_20260704_111000.jpg", "other/unknown.jpg"))

        def listing(targets, **more):
            options = {"place": True, "taken": False, "sort": "time", "search": "", "page": 0} | more
            return web.candidates(self.config, targets, **options)

        found = listing([target])
        self.assertEqual([f["name"] for f in found["files"]], ["1.jpg", "2.jpg", "0.jpg", "far.jpg"])
        self.assertEqual((found["files"][0]["apart"], found["timed"]), ("10 min apart", True))
        self.assertEqual(listing([target], search="other")["total"], 1)
        # Only the day is known from a WhatsApp name, so there are no minutes to show.
        self.photo("family/IMG-20260704-WA0001.jpg")
        self.scan()
        sent = listing([self.row("family/IMG-20260704-WA0001.jpg")["id"]])["files"]
        self.assertEqual([f["apart"] for f in sent][:3], ["Same day"] * 3)
        # No date to go by: the same folder comes first.
        found = listing([unknown])
        self.assertEqual((found["files"][0]["name"], found["timed"]), ("far.jpg", False))
        self.assertNotIn(target, [f["id"] for f in listing([target], place=False)["files"]])

        def listed(view):
            files = web.listing(self.config, view, "all", "", 0)["files"]
            return next(f for f in files if f["id"] == target)

        self.assertEqual([s["name"] for s in listed("new")["hints"]["place"]["sources"]][0], "1.jpg")
        web.plan_suggestions(self.config, [target])
        self.assertEqual(listed("planned")["plan"]["placeSources"][0]["name"], "1.jpg")
        web.plan(self.config, [target], {"file": self.row("mine/0.jpg")["id"]}, None)
        self.assertEqual([s["name"] for s in listed("planned")["plan"]["placeSources"]], ["0.jpg"])
        web.plan(self.config, [target], {"lat": 1, "lon": 2}, None)  # the map has no photo to show
        self.assertEqual(listed("planned")["plan"]["placeSources"], [])


if __name__ == "__main__":
    unittest.main()
