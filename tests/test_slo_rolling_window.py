"""SLO availability and burn rate are kept as running sums, not recomputed from every sample."""
import time

import pytest

from app import observability as obs
from app.observability import SLO


def test_availability_matches_the_samples():
    slo = SLO(name="t", target=0.9)
    for ok in [True] * 8 + [False] * 2:
        slo.record(ok, 10.0)
    assert slo.availability() == pytest.approx(0.8)
    assert slo.burn_rate() == pytest.approx((1 - 0.8) / (1 - 0.9))


def test_no_samples_means_no_availability():
    assert SLO(name="t").availability() is None
    assert SLO(name="t").burn_rate() is None


def test_latency_threshold_counts_slow_requests_as_failures():
    slo = SLO(name="t", target=0.99, latency_threshold_ms=100.0)
    slo.record(True, 50.0)
    slo.record(True, 500.0)
    assert slo.availability() == pytest.approx(0.5)


def test_old_buckets_leave_the_rolling_window(monkeypatch):
    slo = SLO(name="t", rolling_window_seconds=60)
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(obs.time, "time", lambda: clock["now"])
    for _ in range(10):
        slo.record(False, 1.0)
    clock["now"] += 30
    for _ in range(10):
        slo.record(True, 1.0)
    assert slo.availability() == pytest.approx(0.5)
    clock["now"] += 45                      # the failures are now 75 s old, the successes 45 s
    assert slo.availability() == pytest.approx(1.0)
    clock["now"] += 100                     # everything has expired
    assert slo.availability() is None
    assert len(slo._buckets) == 0 and slo._win_total == 0 and slo._win_good == 0


def test_other_windows_still_scan_the_samples(monkeypatch):
    slo = SLO(name="t", rolling_window_seconds=3600)
    clock = {"now": 2_000_000.0}
    monkeypatch.setattr(obs.time, "time", lambda: clock["now"])
    slo.record(False, 1.0)
    clock["now"] += 120
    slo.record(True, 1.0)
    assert slo.availability(window_seconds=60) == pytest.approx(1.0)
    assert slo.availability(window_seconds=3600) == pytest.approx(0.5)


def test_recording_cost_does_not_grow_with_the_number_of_samples():
    small, large = SLO(name="s"), SLO(name="l")
    for _ in range(50_000):
        large.record(True, 1.0)

    def cost(slo: SLO) -> float:
        # The best of a few runs: a shared CI runner can stall any single one
        # for a few hundred milliseconds, which is noise, not cost.
        best = float("inf")
        for _ in range(5):
            start = time.perf_counter()
            for _ in range(2_000):
                slo.record(True, 1.0)
                slo.burn_rate()
            best = min(best, time.perf_counter() - start)
        return best

    # With a scan per request the loaded SLO is roughly 1000 times slower; allow a wide margin.
    assert cost(large) < cost(small) * 20 + 0.05


def test_tracker_record_updates_gauges_without_scanning():
    tracker = obs.SLOTracker()
    tracker.register("avail", target=0.999)
    for _ in range(100):
        tracker.record("avail", True, 5.0)
    tracker.record("avail", False, 5.0)
    info = tracker.get("avail")
    assert info["sample_count"] == 101
    assert info["availability"] == pytest.approx(100 / 101)


def test_recording_many_at_once_matches_recording_each():
    one_by_one, at_once = SLO(name="a", target=0.9, latency_threshold_ms=100.0), SLO(name="b", target=0.9, latency_threshold_ms=100.0)
    for ok, ms, n in [(True, 20.0, 30), (False, 20.0, 5), (True, 250.0, 7)]:
        for _ in range(n):
            one_by_one.record(ok, ms)
        at_once.record(ok, ms, count=n)
    assert at_once.availability() == pytest.approx(one_by_one.availability())
    assert at_once.burn_rate() == pytest.approx(one_by_one.burn_rate())
    assert len(at_once.samples) == len(one_by_one.samples) == 42
    for p in (0.5, 0.95, 0.99):
        assert at_once.latency_percentile(p) == one_by_one.latency_percentile(p)


def test_recording_more_than_the_sample_cap_keeps_the_cap_and_the_exact_counts():
    slo = SLO(name="t", target=0.9)
    slo.record(True, 5.0, count=slo.samples.maxlen + 10)
    slo.record(False, 5.0, count=0)
    assert len(slo.samples) == slo.samples.maxlen
    assert slo._win_total == slo.samples.maxlen + 10 and slo.availability() == 1.0
