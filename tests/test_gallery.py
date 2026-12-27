"""Tests for browsing, editing one photo and the collection map, on made-up files only."""

import unittest
from datetime import datetime, timedelta

from phototagger import apply, web
from tests.test_phototagger import PHONE, Base


class GalleryTests(Base):
    def setUp(self):
        super().setUp()
        self.photo("trip/b.jpg", *PHONE, "-DateTimeOriginal=2026:03:02 10:00:00", "-ImageDescription=Boat")
        self.photo("trip/a.jpg", "-DateTimeOriginal=2026:03:05 10:00:00")
        self.photo("home/c.jpg")
        self.scan()
        self.ids = {path: self.row(path)["id"] for path in ("trip/b.jpg", "trip/a.jpg", "home/c.jpg")}

    def names(self, *args, **kwargs):
        paths = {value: key for key, value in self.ids.items()}
        return [paths[each] for each in web.order(self.config, *args, **kwargs)]

    def test_everything_is_listed_in_the_order_the_viewer_steps_through(self):
        self.assertEqual(self.names("all", "", "", sort="date"), ["trip/a.jpg", "trip/b.jpg", "home/c.jpg"])
        self.assertEqual(self.names("all", "", ""), ["home/c.jpg", "trip/b.jpg", "trip/a.jpg"])
        self.assertEqual(self.names("all", "", "", scope="trip"), ["trip/b.jpg", "trip/a.jpg"])
        self.assertEqual(self.names("existing", "missing_place", ""), ["home/c.jpg", "trip/a.jpg"])
        self.assertEqual(self.names("new", "", ""), [])
        for sort in web.ORDERS:
            listed = web.listing(self.config, "all", "", "", 0, sort=sort)
            self.assertEqual([file["id"] for file in listed["files"]], web.order(self.config, "all", "", "", sort=sort))

    def test_typed_values_are_planned_and_written(self):
        target = self.ids["home/c.jpg"]
        web.plan(self.config, [target], {"lat": 9.5, "lon": 20.25, "typed": True}, {"at": "2020-02-03T04:05:06"})
        [file] = web.described(self.config, [target])
        self.assertEqual((file["plan"]["placeFrom"], file["plan"]["taken"], file["plan"]["takenFrom"]), ("you", "2020-02-03 04:05:06", "you"))
        self.assertEqual(apply.apply(self.config, [target])["written"], 1)
        [file] = web.described(self.config, [target])
        self.assertEqual((file["taken"], round(file["lat"], 4), file["plan"]), ("2020-02-03 04:05:06", 9.5, None))

    def test_dates_that_make_no_sense_are_refused(self):
        later = str(datetime.now() + timedelta(days=3))
        for text in ("", "yesterday", "2026-13-01T00:00", "0002-01-01T00:00", "2026-01-01T00:00+02:00", later):
            with self.subTest(text), self.assertRaises(ValueError):
                web.plan(self.config, [self.ids["home/c.jpg"]], None, {"at": text})
        self.assertEqual(web.listing(self.config, "planned", "", "", 0)["total"], 0)

    def test_metadata_and_map(self):
        tags = {tag["name"]: tag["value"] for tag in web.all_metadata(self.config, self.ids["trip/b.jpg"])}
        self.assertEqual((tags["ImageDescription"], tags["ImageSize"]), ("Boat", "64x48"))
        self.assertNotIn("Directory", tags)
        self.assertIsNone(web.all_metadata(self.config, 999))
        found = web.collection(self.config, "", False, "")
        self.assertEqual(([point[0] for point in found["points"]], found["without"]), ([self.ids["trip/b.jpg"]], 2))
        self.assertEqual(web.collection(self.config, "home", False, ""), {"points": [], "without": 1})


if __name__ == "__main__":
    unittest.main()
