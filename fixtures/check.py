"""Trusted, dependency-free demo harness. The only repository input is JSON."""
import json
import sys
import unittest
from pathlib import Path

scenario = sys.argv[1]


class ForecastWindow(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(Path("forecast.json").read_text())

    def test_default_window(self):
        self.assertIn(self.config["default"], self.config["hours"])

    def test_extended_window(self):
        if scenario == "skip":
            self.skipTest("optional provider disabled in the demo")
        required = 48 if scenario == "fail" else 6
        self.assertIn(required, self.config["hours"], "requested forecast window unavailable")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ForecastWindow)
    print("Forecast check · " + scenario, flush=True)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
