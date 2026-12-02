# Tests for infrastructure.py
# run from project folder:  python -m unittest -v

import json
import os
import unittest

import infrastructure as infra


class ScoreTests(unittest.TestCase):
    def test_to_unit_distance(self):
        # distance: lower is better (good 1 km, poor 3 km)
        self.assertEqual(infra.to_unit("access", 0.5, 1, 3), 1.0)
        self.assertEqual(infra.to_unit("access", 2, 1, 3), 0.5)
        self.assertEqual(infra.to_unit("access", 5, 1, 3), 0.0)
        self.assertEqual(infra.to_unit("access", None, 1, 3), None)

    def test_to_unit_higher_is_better(self):
        self.assertEqual(infra.to_unit("percent", 60, 50, 0), 1.0)
        self.assertEqual(infra.to_unit("percent", 25, 50, 0), 0.5)
        self.assertEqual(infra.to_unit("value", 10, 150, 30), 0.0)

    def test_all_16_categories(self):
        self.assertEqual(len(infra.categories), 16)
        for name, setup in infra.categories.items():
            self.assertTrue(setup["measures"], name)
            self.assertIn(setup["confidence"], ("high", "medium", "low"), name)


class FacilityTests(unittest.TestCase):
    def test_facility_types(self):
        self.assertEqual(infra.facility_types({"amenity": "hospital"}), ["hospital"])
        self.assertEqual(infra.facility_types({"amenity": "bank", "atm": "yes"}), ["bank", "atm"])
        self.assertIn("metro_station", infra.facility_types(
            {"railway": "station", "name": "Noida Sector 18", "network": "Delhi Metro"}))
        self.assertNotIn("metro_station", infra.facility_types({"railway": "station", "name": "Ghaziabad"}))
        self.assertEqual(infra.facility_types({"amenity": "bench"}), [])

    def test_quadkey(self):
        # zoom 1: top-left quarter of the world is "0", bottom-right is "3"
        self.assertEqual(infra.quadkey(45, -90, 1), "0")
        self.assertEqual(infra.quadkey(-45, 90, 1), "3")
        self.assertEqual(len(infra.quadkey(28.5, 77.4, 10)), 10)


class OutputTests(unittest.TestCase):
    def test_output_has_assessment(self):
        path = os.path.join(infra.output_folder, "all_sectors.json")
        with open(path, encoding="utf-8") as f:
            records = json.load(f)
        if "infrastructure_assessment" not in records[0]:
            self.skipTest("run infrastructure.py first")
        for r in records:
            a = r["infrastructure_assessment"]
            self.assertEqual(set(a), set(infra.categories), r["sector_name"])
            for c in a.values():
                self.assertTrue(c["score"] == None or 1 <= c["score"] <= 10)
                self.assertIn("available_infrastructure", c)
                self.assertIn("gaps", c)


if __name__ == "__main__":
    unittest.main()
