from __future__ import annotations

from dataclasses import replace

from broker.config import Settings
from broker.models import QUEUED, Job
from broker.scheduler import Capacity, plan

SETTINGS = Settings()


def job(job_id: int, team: str = "vision", gpus: int = 1, priority: str = "normal", at: int = 0) -> Job:
    return Job(job_id, team, gpus, 3600, priority, QUEUED, None, None, at, None, None)


def node(node_id: str, team: str = "vision", gpus: int = 8, free: int | None = None, ready: bool = True):
    return Capacity(node_id, team, gpus, gpus if free is None else free, ready)


def test_job_starts_on_a_ready_node_of_its_team_with_room():
    result = plan([job(1, gpus=2)], [node("a", free=2)], SETTINGS)
    assert result.starts == [(1, "a")]
    assert result.launches == []


def test_job_never_goes_to_another_teams_node():
    result = plan([job(1, team="nlp")], [node("a", team="vision")], SETTINGS)
    assert result.starts == []
    assert result.launches == [("nlp", "gpu-s")]


def test_fullest_node_with_room_is_chosen():
    fleet = [node("roomy", free=6), node("snug", free=2), node("full", free=0)]
    assert plan([job(1, gpus=2)], fleet, SETTINGS).starts == [(1, "snug")]


def test_ready_node_is_preferred_to_one_still_booting():
    fleet = [node("booting", free=1, ready=False), node("ready", free=5)]
    assert plan([job(1)], fleet, SETTINGS).starts == [(1, "ready")]


def test_job_waits_for_a_booting_node_instead_of_launching_another():
    result = plan([job(1, gpus=4)], [node("booting", gpus=4, ready=False)], SETTINGS)
    assert result.starts == []
    assert result.launches == []


def test_booting_capacity_is_not_promised_twice():
    result = plan([job(1, gpus=4), job(2, gpus=4)], [node("booting", gpus=4, ready=False)], SETTINGS)
    assert result.launches == [("vision", "gpu-m")]


def test_launches_the_smallest_type_that_fits_the_job():
    assert plan([job(1, gpus=1)], [], SETTINGS).launches == [("vision", "gpu-s")]
    assert plan([job(1, gpus=2)], [], SETTINGS).launches == [("vision", "gpu-m")]
    assert plan([job(1, gpus=4)], [], SETTINGS).launches == [("vision", "gpu-m")]
    assert plan([job(1, gpus=8)], [], SETTINGS).launches == [("vision", "gpu-l")]


def test_later_jobs_share_the_node_launched_in_the_same_pass():
    result = plan([job(1, gpus=2), job(2, gpus=2), job(3, gpus=2)], [], SETTINGS)
    assert result.launches == [("vision", "gpu-m"), ("vision", "gpu-m")]


def test_fleet_limit_is_respected():
    fleet = [node(f"n{i}", team="speech", free=0) for i in range(10)]
    assert plan([job(1)], fleet, replace(SETTINGS, max_nodes_per_team=10)).launches == []


def test_team_limit_is_respected_while_other_teams_can_still_launch():
    fleet = [node(f"n{i}", team="vision", free=0) for i in range(5)]
    result = plan([job(1, team="vision"), job(2, team="nlp")], fleet, SETTINGS)
    assert result.launches == [("nlp", "gpu-s")]


def test_no_launch_of_a_type_the_provider_just_refused():
    result = plan([job(1, gpus=1), job(2, gpus=8)], [], SETTINGS, unavailable={"gpu-s"})
    assert result.launches == [("vision", "gpu-l")]


def test_within_a_team_priority_comes_before_age():
    queued = [job(1, priority="low", at=0), job(2, priority="normal", at=10), job(3, priority="high", at=20)]
    result = plan(queued, [node("a", gpus=1)], SETTINGS)
    assert result.starts == [(3, "a")]


def test_fair_order_gives_the_last_slot_to_the_team_holding_least():
    fleet = [node(f"v{i}", team="vision", free=0) for i in range(4)]
    fleet += [node(f"s{i}", team="speech", free=0) for i in range(5)]
    queued = [job(1, team="vision", priority="high", at=0), job(2, team="nlp", priority="low", at=50)]

    assert plan(queued, fleet, SETTINGS).launches == [("nlp", "gpu-s")]


def test_fifo_order_gives_the_last_slot_to_the_highest_priority_then_oldest_job():
    fleet = [node(f"v{i}", team="vision", free=0) for i in range(4)]
    fleet += [node(f"s{i}", team="speech", free=0) for i in range(5)]
    queued = [job(1, team="vision", priority="high", at=0), job(2, team="nlp", priority="low", at=50)]
    fifo = replace(SETTINGS, queue_order="fifo", max_nodes_per_team=10)

    assert plan(queued, fleet, fifo).launches == [("vision", "gpu-s")]


def test_plan_does_not_modify_its_inputs():
    fleet = [node("a", free=4)]
    plan([job(1, gpus=4)], fleet, SETTINGS)
    assert fleet[0].free == 4
