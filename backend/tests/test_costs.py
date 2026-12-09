from __future__ import annotations

import pytest

from broker.config import HOUR, MINUTE, Settings
from broker.costs import cost_report
from broker.simulation import Simulation

BOOT = 5 * MINUTE


def report(sim: Simulation, start: int | None = None, end: int | None = None):
    return cost_report(sim.conn, sim.settings, sim.clock.now(), start, end)


def one_job_story(sim: Simulation) -> None:
    """A 2-GPU job runs for an hour on a gpu-m ($4.50/h for 4 GPUs).

    0:00 launch, 0:05 ready and job starts, 1:05 job ends, 1:15 node reaped: 75 billed minutes.
    """
    sim.broker.submit("vision", 2, HOUR)
    sim.run_until_quiet()
    assert sim.clock.now() == 75 * MINUTE


def test_usage_and_idle_for_one_job(sim):
    one_job_story(sim)
    [vision] = report(sim)

    assert vision.team == "vision"
    assert vision.gpu_hours == pytest.approx(2.0)
    assert vision.usage_cost == pytest.approx(2 * 4.50 / 4)  # two of the node's four GPUs for an hour
    assert vision.total_cost == pytest.approx(4.50 * 75 / 60)
    # idle = 15 minutes of an empty node, plus the two GPUs nobody used during the job's hour
    assert vision.idle_cost == pytest.approx(4.50 * 15 / 60 + 2 * 4.50 / 4)


def test_window_clips_jobs_and_nodes(sim):
    one_job_story(sim)
    [vision] = report(sim, start=35 * MINUTE, end=65 * MINUTE)

    assert vision.gpu_hours == pytest.approx(1.0)
    assert vision.usage_cost == pytest.approx(1.125)
    assert vision.total_cost == pytest.approx(2.25)


def test_adjacent_windows_add_up_to_the_whole(sim):
    one_job_story(sim)
    whole = report(sim)[0]
    parts = [report(sim, a, b)[0] for a, b in [(None, 20 * MINUTE), (20 * MINUTE, HOUR), (HOUR, None)]]

    assert sum(p.gpu_hours for p in parts) == pytest.approx(whole.gpu_hours)
    assert sum(p.total_cost for p in parts) == pytest.approx(whole.total_cost)


def test_each_team_pays_for_its_own_nodes(sim):
    sim.broker.submit("vision", 1, HOUR)  # gpu-s, $1.00/h
    sim.broker.submit("speech", 8, HOUR)  # gpu-l, $8.50/h
    sim.run_until_quiet()
    speech, vision = report(sim)

    assert (speech.team, vision.team) == ("speech", "vision")
    assert vision.total_cost == pytest.approx(1.00 * 75 / 60)
    assert speech.total_cost == pytest.approx(8.50 * 75 / 60)
    assert speech.usage_cost == pytest.approx(8.50)  # the node was full, so only boot and idle tail are idle
    assert speech.idle_cost == pytest.approx(8.50 * 15 / 60)


def test_job_cancelled_before_it_starts_has_no_usage_but_its_node_is_still_paid_for(sim):
    job, _ = sim.broker.submit("vision", 1, HOUR)
    sim.broker.cancel(job.id)
    sim.run_until_quiet()
    [vision] = report(sim)

    assert vision.gpu_hours == 0
    assert vision.usage_cost == 0
    assert vision.idle_cost == pytest.approx(1.00 * 15 / 60)  # boots for 5 minutes, idles for 10


def test_node_given_back_early_is_still_charged_the_minimum(sim, monkeypatch):
    monkeypatch.setattr(sim.provider, "_settings", Settings(dud_rate=1.0, outage_rate=0.0))
    sim.broker.submit("vision", 1, HOUR)  # a dud: given up on after 9 minutes
    sim.advance(9 * MINUTE)
    monkeypatch.undo()
    [dud, _replacement] = sim.broker.list_nodes(include_terminated=True)
    assert dud.terminated_at == 9 * MINUTE

    # the dud's ten-minute minimum, plus the first minute of its replacement
    [vision] = report(sim, end=10 * MINUTE)
    assert vision.total_cost == pytest.approx(1.00 * 10 / 60 + 1.00 * 1 / 60)


@pytest.mark.parametrize("at_minute", [0, 3, 12, 59, 200, 2000])
def test_report_total_always_equals_the_provider_invoice(at_minute):
    sim = Simulation(":memory:", Settings(start_time=0))  # random boots, duds and outages
    for i in range(40):  # a job every four minutes until the moment we look
        if i * 4 >= at_minute:
            break
        sim.advance_to(i * 4 * MINUTE)
        sim.broker.submit(["vision", "nlp", "speech"][i % 3], [1, 2, 4, 8][i % 4], (10 + 7 * i) * MINUTE)
    sim.advance_to(at_minute * MINUTE)

    assert sum(team.total_cost for team in report(sim)) == pytest.approx(sim.provider.invoice())
