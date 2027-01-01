import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import storage_trends as trends

DAY = 86400
MIB = 2 ** 20
BASE = 100 * DAY


def snapshot(scope="scope", volume="volume", at=BASE, allocated=2, free=20, partial=False):
    return trends.sample({
        "partial": partial, "host": "host",
        "projects": {"project": {"filesystem_id": volume, "directory_id": "directory",
                                 "allocated_bytes": allocated * MIB}},
        "volumes": {volume: {"free_bytes": free * MIB}},
    }, scope, at)


class Trends(unittest.TestCase):
    def test_forecast_volume_drawdown_and_remount(self):
        gib = 1 << 30
        readings = [
            {"at": BASE + i * DAY, "scope": "scope", "volumes": {
                "volume": {"free_bytes": (10 - i) * gib, "capacity_bytes": 20 * gib}}}
            for i in range(3)
        ]
        result = trends.forecast(readings, "volume", 5 * gib, 9 * gib, BASE + 2 * DAY)
        self.assertEqual(result["bytes_per_day"], gib)
        self.assertEqual(result["seconds_to_minimum"], 259200)
        self.assertEqual(result["seconds_to_target"], 0)
        readings[-1]["volumes"]["new_mount"] = readings[-1]["volumes"].pop("volume")
        remounted = trends.forecast(readings, "new_mount", 5 * gib, 9 * gib, BASE + 2 * DAY)
        self.assertIsNone(remounted["seconds_to_minimum"])

    def test_partial_does_not_replace(self):
        first = snapshot()
        self.assertIsNone(snapshot(partial=True))
        self.assertEqual(trends.record([first], None), [first])

    def test_remount_breaks_series(self):
        change = trends.compare(snapshot(), snapshot(volume="replacement", at=BASE + 1))
        self.assertIsNone(change["projects"]["project"]["growth_bytes"])
        self.assertEqual(change["projects"]["project"]["reason"], "filesystem_changed")

    def test_overlapping_measurements(self):
        change = trends.compare(snapshot(), snapshot(at=BASE + DAY, allocated=6, free=10))
        self.assertEqual(change["projects"]["project"]["growth_bytes"], 4 * MIB)
        self.assertEqual(change["volumes"]["volume"]["free_delta_bytes"], -10 * MIB)
        self.assertEqual(change["volumes"]["volume"]["elapsed_seconds"], DAY)

    def test_scope_change(self):
        change = trends.compare(snapshot(), snapshot(scope="changed", at=BASE + 1))
        self.assertEqual(change["projects"]["project"]["reason"], "scope_changed")

    def test_out_of_order(self):
        first, reverse = snapshot(), snapshot(at=BASE - 1)
        self.assertEqual(trends.record([first], reverse), [first])
        self.assertEqual(trends.compare(first, reverse)["projects"]["project"]["reason"], "clock_reversed")

    def test_window_bound(self):
        samples = [snapshot(at=BASE + i) for i in range(91)]
        self.assertEqual(trends.record(samples[:-1], samples[-1]), samples[-90:])
        self.assertEqual(trends.record(samples, snapshot(at=BASE + 100 * DAY)), [snapshot(at=BASE + 100 * DAY)])
        change = trends.compare(samples[-1], snapshot(at=BASE + 100 * DAY))
        self.assertEqual(change["projects"]["project"]["reason"], "sample_gap")
