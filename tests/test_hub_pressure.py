# tests/test_hub_pressure.py
import unittest
from math import inf, nan, nextafter

from server.hub.pressure import decide

GOOD = dict(
    environment_id="e",
    generation=1,
    observed_at=1000,
    segment_available=True,
    available_bytes=1000,
    reserve_bytes=100,
    capture_bound_bytes=100,
    baseline_p99_ms=100,
    current_p99_ms=100,
    timeout_delta_pp=0,
)
LATENCY = ("baseline_p99_ms", "current_p99_ms", "timeout_delta_pp")


def run(now=1000, **changes):
    return decide(GOOD | changes, env_id="e", generation=1, now=now)


class PressureTests(unittest.TestCase):
    def test_required_fields_fail_closed(self):
        for key in GOOD.keys() - set(LATENCY):
            missing = {k: v for k, v in GOOD.items() if k != key}
            self.assertEqual(decide(missing, env_id="e", generation=1, now=1000)[0], "pause", key)
            for bad in (None, False, 0, -1, 1.5, "x", nan, inf):
                with self.subTest(key=key, bad=bad):
                    self.assertEqual(run(**{key: bad})[0], "pause")
        for bad in (None, [], "x"):
            self.assertEqual(decide(bad, env_id="e", generation=1, now=1000)[0], "pause")
        self.assertEqual(run(generation=2)[0], "pause")

    def test_age_boundaries_and_clock(self):
        self.assertEqual(run(observed_at=990), ("normal", None))
        for observed in (989, 1001, 10**400, -(10**400)):
            self.assertEqual(run(observed_at=observed), ("pause", "stale_sample"))
        for now in (1010.01, 999.9, nan, inf, -inf, None, True):
            self.assertEqual(run(now=now), ("pause", "stale_sample"))

    def test_disk_boundaries(self):
        for available, mode in ((199, "pause"), (200, "slow"), (299, "slow"), (300, "normal")):
            self.assertEqual(run(available_bytes=available)[0], mode)

    def test_missing_or_invalid_latency_is_slow(self):
        for key in LATENCY:
            missing = {k: v for k, v in GOOD.items() if k != key}
            self.assertEqual(decide(missing, env_id="e", generation=1, now=1000)[0], "slow")
            for bad in (None, True, "1", nan, inf, -inf):
                self.assertEqual(run(**{key: bad}), ("slow", "latency_unknown"))
        for key in LATENCY[:2]:
            for bad in (0, -1):
                self.assertEqual(run(**{key: bad})[0], "slow")
        self.assertEqual(run(baseline_p99_ms=None, timeout_delta_pp=1)[0], "pause")

    def test_latency_thresholds(self):
        self.assertEqual(run(current_p99_ms=105)[0], "normal")
        self.assertEqual(run(baseline_p99_ms=3.0, current_p99_ms=3.15)[0], "normal")
        above = nextafter(3.15, inf)
        self.assertEqual(run(baseline_p99_ms=3.0, current_p99_ms=above)[0], "pause")
        self.assertEqual(run(timeout_delta_pp=0.01)[0], "normal")
        self.assertEqual(run(timeout_delta_pp=nextafter(0.01, inf))[0], "pause")
        self.assertEqual(run(timeout_delta_pp=-1e308)[0], "normal")

    def test_extreme_numbers(self):
        huge, limit = 10**5000, 105 * 10**4998
        self.assertEqual(run(baseline_p99_ms=huge, current_p99_ms=limit)[0], "normal")
        self.assertEqual(run(baseline_p99_ms=huge, current_p99_ms=limit + 1)[0], "pause")
        self.assertEqual(run(baseline_p99_ms=5e-324, current_p99_ms=1e308)[0], "pause")
        self.assertEqual(run(available_bytes=huge)[0], "normal")


if __name__ == "__main__":
    unittest.main()
