from __future__ import annotations

from dataclasses import replace

import pytest

from broker.clock import SimClock
from broker.config import HOUR, MINUTE, Settings
from broker.db import connect
from broker.provider import CapacityUnavailable, FakeProvider, QuotaExceeded


def make(settings: Settings):
    conn = connect(":memory:")
    clock = SimClock(conn, start_time=0)
    return FakeProvider(conn, clock, settings), clock


def test_node_becomes_ready_after_its_boot_time(calm):
    provider, clock = make(calm)
    node_id = provider.launch_node("gpu-s")

    clock.set(5 * MINUTE - 1)
    assert provider.poll() == []
    clock.set(5 * MINUTE)
    assert provider.poll() == [(node_id, "ready")]
    assert provider.poll() == []  # reported once


def test_boot_times_stay_in_the_documented_range():
    provider, _ = make(Settings(dud_rate=0.0, outage_rate=0.0, max_nodes=200))
    for _ in range(200):
        provider.launch_node("gpu-s")
    boots = [r[0] for r in provider._conn.execute("SELECT ready_at - launched_at FROM provider_nodes")]
    assert min(boots) >= 4 * MINUTE and max(boots) <= 8 * MINUTE
    assert len(set(boots)) > 50  # they really vary


def test_dud_launch_is_reported_failed_after_fifteen_minutes_and_billed_until_then(calm):
    provider, clock = make(replace(calm, dud_rate=1.0))
    node_id = provider.launch_node("gpu-m")

    clock.set(15 * MINUTE - 1)
    assert provider.poll() == []
    clock.set(15 * MINUTE)
    assert provider.poll() == [(node_id, "failed")]
    clock.set(2 * HOUR)
    assert provider.invoice() == pytest.approx(4.50 * 15 / 60)


def test_billing_is_per_second_with_a_ten_minute_minimum(calm):
    provider, clock = make(calm)
    short = provider.launch_node("gpu-l")
    clock.set(3 * MINUTE)
    provider.terminate_node(short)
    assert provider.invoice() == pytest.approx(8.50 * 10 / 60)  # the minimum, not 3 minutes

    long = provider.launch_node("gpu-s")
    clock.set(3 * MINUTE + 1234)
    provider.terminate_node(long)
    assert provider.invoice() == pytest.approx(8.50 * 10 / 60 + 1.00 * 1234 / 3600)


def test_launch_beyond_the_quota_is_refused(calm):
    provider, _ = make(replace(calm, max_nodes=2))
    first = provider.launch_node("gpu-s")
    provider.launch_node("gpu-s")
    with pytest.raises(QuotaExceeded):
        provider.launch_node("gpu-s")

    provider.terminate_node(first)
    provider.launch_node("gpu-s")  # a terminated node no longer counts


def test_capacity_outages_come_in_bursts():
    provider, clock = make(Settings(outage_rate=0.3, max_nodes=10_000))
    refused = []
    for minute in range(48 * 60):
        clock.set(minute * MINUTE)
        try:
            provider.launch_node("gpu-s")
            refused.append(False)
        except CapacityUnavailable:
            refused.append(True)

    assert any(refused) and not all(refused)
    runs = [len(run) for run in "".join("x" if r else " " for r in refused).split()]
    assert min(runs) >= 10  # every outage lasts at least ten consecutive minutes


def test_same_seed_gives_the_same_weather():
    def history(seed):
        provider, clock = make(Settings(seed=seed, max_nodes=10_000))
        outcomes = []
        for step in range(300):
            clock.set(step * 7 * MINUTE)
            try:
                provider.launch_node("gpu-m")
            except CapacityUnavailable:
                outcomes.append("refused")
        rows = provider._conn.execute("SELECT ready_at, fails_at FROM provider_nodes ORDER BY id")
        return outcomes, [tuple(r) for r in rows]

    assert history(1) == history(1)
    assert history(1) != history(2)


def test_interruptible_node_costs_35_percent_and_is_taken_back_with_two_minutes_notice(calm):
    provider, clock = make(calm)
    node_id = provider.launch_node("gpu-l", interruptible=True)
    provider._conn.execute("UPDATE provider_nodes SET reclaim_at = ?", (2 * HOUR,))
    clock.set(5 * MINUTE)
    assert provider.poll() == [(node_id, "ready")]

    assert provider.next_event_at() == 2 * HOUR - 2 * MINUTE
    clock.set(2 * HOUR - 2 * MINUTE)
    assert provider.poll() == [(node_id, "notice")]
    assert provider.poll() == []

    clock.set(2 * HOUR)
    assert provider.poll() == [(node_id, "reclaimed")]
    assert provider.alive() == set()
    clock.set(9 * HOUR)
    assert provider.invoice() == pytest.approx(8.50 * 0.35 * 2)  # billing stopped when it was taken


def test_normal_nodes_are_never_taken_back(calm):
    provider, clock = make(calm)
    node_id = provider.launch_node("gpu-s")
    clock.set(5 * MINUTE)
    provider.poll()

    assert provider.next_event_at() is None
    clock.set(1000 * HOUR)
    assert provider.poll() == [] and provider.alive() == {node_id}


def test_about_five_percent_of_interruptible_nodes_are_taken_back_in_any_hour():
    provider, _ = make(Settings(dud_rate=0.0, outage_rate=0.0, max_nodes=5000, start_time=0))
    for _ in range(4000):
        provider.launch_node("gpu-s", interruptible=True)
    lifetimes = [row[0] for row in provider._conn.execute("SELECT reclaim_at FROM provider_nodes")]

    assert sum(life < HOUR for life in lifetimes) / len(lifetimes) == pytest.approx(0.05, abs=0.01)
    assert sum(lifetimes) / len(lifetimes) == pytest.approx(20 * HOUR, rel=0.05)
