# Tests for find_neighbours.py and nearby_search.py
# run from project folder:  python -m unittest -v

import json
import math
import os
import tempfile
import unittest
from unittest import mock

from shapely.geometry import shape

import find_neighbours as fn
import nearby_search as ns

LAT0 = 28.5
LNG0 = 77.4
KX = 111320 * math.cos(math.radians(LAT0))
KY = 110574


# rectangle x, y, width, height in metres -> polygon in metres (same projection as the script)
def rect(x, y, w, h=None):
    if h == None:
        h = w
    points = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
    coords = [[[LNG0 + px / KX, LAT0 + py / KY] for px, py in points]]
    return fn.to_metres(shape({"type": "Polygon", "coordinates": coords}))


# 3x3 grid of 500 m sectors with 40 m roads:
#   7 8 9
#   4 5 6
#   1 2 3
def grid():
    sectors = {}
    n = 1
    for row in range(3):
        for col in range(3):
            sectors["Sector " + str(n)] = rect(col * 540, row * 540, 500)
            n += 1
    return sectors


def empty_overrides():
    return {"confirm": {}, "add": {}, "remove": {}}


def build(sectors, overrides=None):
    records, pairs = fn.build(sectors, {}, overrides or empty_overrides())
    return {r["sector_name"]: r for r in records}, pairs


def info(records, a, b):
    for x in records[a]["neighbours"] + records[a]["possible_neighbours"]:
        if x["sector"] == b:
            return x
    return None


class NameTests(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(fn.clean_name("Sector 140 A"), "Sector 140A")
        self.assertEqual(fn.clean_name("sector-140a, Noida"), "Sector 140A")
        self.assertEqual(fn.clean_name("Sector 18"), "Sector 18")
        self.assertEqual(fn.clean_name("ELECTRICITY OFFICE SECTOR-150"), None)
        self.assertEqual(fn.clean_name("D Block Market, Sector 30, Noida"), None)
        self.assertEqual(fn.clean_name(None), None)

    def test_sort(self):
        names = ["Sector 10A", "Sector 9", "Sector 10", "Sector 100"]
        self.assertEqual(sorted(names, key=fn.sector_number),
                         ["Sector 9", "Sector 10", "Sector 10A", "Sector 100"])


class RuleTests(unittest.TestCase):
    def test_grid(self):
        r, pairs = build(grid())
        # across a 40 m road with 500 m frontage
        self.assertEqual(info(r, "Sector 5", "Sector 2")["relation"], "adjacent")
        self.assertEqual(info(r, "Sector 5", "Sector 2")["confidence"], "high")
        # diagonal at a crossroad
        self.assertEqual(info(r, "Sector 5", "Sector 1")["relation"], "corner")
        # sector 5 touches all 8 around it
        self.assertEqual(len(r["Sector 5"]["neighborhood_sectors"]), 8)
        # 1 and 3 have sector 2 between them
        self.assertNotIn("Sector 3", r["Sector 1"]["neighborhood_sectors"])

    def test_thin_sector_in_between_is_blocked(self):
        sectors = {
            "Sector 1": rect(0, 0, 500, 60),
            "Sector 2": rect(520, -200, 40, 500),
            "Sector 3": rect(580, 0, 500, 60),
        }
        r, pairs = build(sectors)
        self.assertNotIn("Sector 3", r["Sector 1"]["neighborhood_sectors"])
        self.assertEqual(pairs[("Sector 1", "Sector 3")]["blocked_by"], "Sector 2")

    def test_long_frontage_beats_corner_in_road(self):
        sectors = {
            "Sector 1": rect(0, 0, 1000, 500),
            "Sector 2": rect(0, 540, 1000, 500),
            "Sector 3": rect(1010, 480, 300, 80),  # pokes into the road
        }
        r, pairs = build(sectors)
        self.assertIn("Sector 2", r["Sector 1"]["neighborhood_sectors"])

    def test_wide_road_is_only_possible(self):
        sectors = {"Sector 1": rect(0, 0, 800, 500), "Sector 2": rect(0, 750, 800, 500)}
        r, pairs = build(sectors)
        self.assertEqual(r["Sector 1"]["possible_neighbours"][0]["relation"], "across_wide_road")
        self.assertEqual(r["Sector 1"]["neighbour_method"], "nearest_fallback")

    def test_centroid_inside_two_part_sector(self):
        two_parts = rect(0, 0, 200).union(rect(2000, 0, 200))
        r, pairs = build({"Sector 6": two_parts, "Sector 7": rect(0, 300, 200)})
        self.assertEqual(r["Sector 6"]["centroid_method"], "point_on_surface")


class OverrideTests(unittest.TestCase):
    def test_add_remove_confirm(self):
        overrides = {
            "add": {("Sector 1", "Sector 3"): ""},
            "remove": {("Sector 1", "Sector 5"): "checked on map"},
            "confirm": {("Sector 2", "Sector 5"): ""},
        }
        r, pairs = build(grid(), overrides)
        self.assertIn("Sector 3", r["Sector 1"]["neighborhood_sectors"])
        self.assertIn("Sector 1", r["Sector 3"]["neighborhood_sectors"])
        self.assertNotIn("Sector 1", r["Sector 5"]["neighborhood_sectors"])
        self.assertEqual(info(r, "Sector 5", "Sector 2")["confidence"], "verified")

    def test_load_overrides_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ov.json")
            with open(path, "w") as f:
                json.dump({"add": [["sector 16a", "Sector 18"]],
                           "remove": [{"pair": ["Sector 2", "Sector 4"], "note": "x"}]}, f)
            ov = fn.load_overrides(path)
            self.assertIn(("Sector 16A", "Sector 18"), ov["add"])
            self.assertEqual(ov["remove"][("Sector 2", "Sector 4")], "x")

            with open(path, "w") as f:
                json.dump({"add": [["Sector 1", "Sector 2"]], "remove": [["Sector 2", "Sector 1"]]}, f)
            with self.assertRaises(SystemExit):
                fn.load_overrides(path)

    def test_unknown_sector_in_overrides(self):
        with self.assertRaises(SystemExit):
            build(grid(), {"add": {("Sector 1", "Sector 99"): ""}, "remove": {}, "confirm": {}})


class CheckTests(unittest.TestCase):
    def test_finds_problems(self):
        records = [
            {"sector_name": "Sector 1", "centroid": {"lat": 28.5, "lng": 77.4},
             "neighborhood_sectors": ["Sector 2", "Sector 9"], "neighbour_method": "polygon"},
            {"sector_name": "Sector 2", "centroid": {"lat": 10, "lng": 77.4},
             "neighborhood_sectors": [], "neighbour_method": "polygon"},
        ]
        with self.assertRaises(SystemExit) as e:
            fn.check_records(records)
        for text in ("unknown neighbour Sector 9", "no neighbours", "outside noida", "not both ways"):
            self.assertIn(text, str(e.exception))


class RealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sectors, plan_area = fn.load_sectors()
        records, pairs = fn.build(sectors, plan_area, empty_overrides())
        cls.r = {x["sector_name"]: x for x in records}

    def test_known_neighbours(self):
        self.assertTrue({"Sector 17", "Sector 19", "Sector 27", "Sector 38A"}
                        <= set(self.r["Sector 18"]["neighborhood_sectors"]))
        self.assertTrue({"Sector 149", "Sector 152", "Sector 148A"}
                        <= set(self.r["Sector 150"]["neighborhood_sectors"]))
        self.assertIn("Sector 14A", self.r["Sector 14"]["neighborhood_sectors"])
        self.assertIn("Sector 133", self.r["Sector 132"]["neighborhood_sectors"])

    def test_not_neighbours(self):
        self.assertNotIn("Sector 4", self.r["Sector 2"]["neighborhood_sectors"])  # sector 3 between
        self.assertNotIn("Sector 148", self.r["Sector 150"]["neighborhood_sectors"])
        possible = [x["sector"] for x in self.r["Sector 18"]["possible_neighbours"]]
        self.assertIn("Sector 16A", possible)

    def test_all_sectors(self):
        self.assertGreaterEqual(len(self.r), 180)


class SearchTests(unittest.TestCase):
    def test_find_sector(self):
        self.assertEqual(ns.find_sector("2bhk near sector-150 noida"), "Sector 150")
        self.assertEqual(ns.find_sector("Sec 18 market"), "Sector 18")
        self.assertEqual(ns.find_sector("sector18"), "Sector 18")
        self.assertEqual(ns.find_sector("flat in sector 93 a"), "Sector 93A")
        self.assertEqual(ns.find_sector("sector 18 b block"), "Sector 18")
        self.assertEqual(ns.find_sector("sector 103"), "Sector 103")
        self.assertEqual(ns.find_sector("flat in noida"), None)
        self.assertEqual(ns.find_sector("sector 1500"), None)

    def test_nearby_levels(self):
        level1 = ns.get_nearby_sectors("Sector 150")
        self.assertIn("Sector 149", level1)
        levels = ns.get_nearby_levels("Sector 150", 2)
        self.assertEqual(levels[0], level1)
        self.assertNotIn("Sector 150", levels[1])
        self.assertEqual(ns.get_nearby_sectors("sector-150"), level1)

    def test_search_nearby(self):
        data = {"Sector 150": ["a"], "Sector 149": ["b"]}
        result = ns.search_nearby("flat in sector 150", lambda s: data.get(s, []), min_results=2)
        self.assertEqual(result["sector"], "Sector 150")
        self.assertEqual(sorted(result["results"]), ["a", "b"])
        self.assertEqual(ns.search_nearby("noida", lambda s: [])["sector"], None)

    def test_sector_at_and_nearest(self):
        c = ns.centroids["Sector 150"]
        self.assertEqual(ns.sector_at(c[0], c[1]), "Sector 150")
        self.assertEqual(ns.nearest_sectors(c[0], c[1], 1), ["Sector 150"])
        # every centroid is inside its own sector
        wrong = [s for s, p in ns.centroids.items() if ns.sector_at(p[0], p[1]) != s]
        self.assertEqual(wrong, [])

    def test_google_address_check(self):
        self.assertTrue(ns.address_has_sector("Block A, Sector-3, Noida", "Sector 3"))
        for address in ("Sector 30, Noida", "Sector 103, Noida", "Sector 3A, Noida", "Sector 3, Gurugram"):
            self.assertFalse(ns.address_has_sector(address, "Sector 3"), address)

    def test_google_fallback(self):
        c = ns.centroids["Sector 150"]
        response = mock.Mock()
        response.json.return_value = {"places": [
            {"formattedAddress": "Sector 13, Noida", "location": {"latitude": c[0], "longitude": c[1]}}]}
        with mock.patch.object(ns, "GOOGLE_API_KEY", "key"), \
                mock.patch.object(ns.requests, "post", return_value=response), \
                mock.patch.dict(ns.google_cache, clear=True):
            self.assertEqual(ns.get_nearby_sectors("Sector 13")[0], "Sector 150")

    def test_google_error_not_cached(self):
        with mock.patch.object(ns, "GOOGLE_API_KEY", "key"), \
                mock.patch.object(ns.requests, "post", side_effect=ConnectionError("down")), \
                mock.patch.dict(ns.google_cache, clear=True), \
                mock.patch("builtins.print"):
            self.assertEqual(ns.get_location_from_google("Sector 13"), None)
            self.assertNotIn("Sector 13", ns.google_cache)


if __name__ == "__main__":
    unittest.main()
