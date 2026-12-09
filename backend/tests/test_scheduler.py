from __future__ import annotations

from dataclasses import replace

from broker.config import Settings
from broker.models import QUEUED, RUNNING, Job
from broker.scheduler import Capacity, plan

SETTINGS = Settings(max_nodes=10, max_nodes_per_team=5)


def job(job_id: int, team: str = "vision", gpus: int = 1, priority: str = "normal", at: int = 0) -> Job:
    return Job(job_id, team, gpus, 3600, priority, QUEUED, None, None, at, None, None)


def running(job_id: int, team: str = "vision", gpus: int = 1) -> Job:
    return Job(job_id, team, gpus, 3600, "normal", RUNNING, None, "somewhere", 0, 0, None)


def node(node_id: str, team: str = "vision", gpus: int = 8, free: int | None = None, ready: bool = True):
    return Capacity(node_id, team, gpus, gpus if free is None else free, ready)


# Placement ------------------------------------------------------------------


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
    assert len(result.launches) == 1


def test_running_jobs_are_not_scheduled_again():
    result = plan([running(1), job(2)], [node("a", gpus=1, free=0)], SETTINGS)
    assert result.starts == []
    assert len(result.launches) == 1


def test_plan_does_not_modify_its_inputs():
    fleet = [node("a", free=4)]
    plan([job(1, gpus=4)], fleet, SETTINGS)
    assert fleet[0].free == 4


# Which node type to launch ----------------------------------------------------


def test_a_lone_job_gets_the_smallest_type_that_fits():
    assert plan([job(1, gpus=1)], [], SETTINGS).launches == [("vision", "gpu-s")]
    assert plan([job(1, gpus=2)], [], SETTINGS).launches == [("vision", "gpu-m")]
    assert plan([job(1, gpus=4)], [], SETTINGS).launches == [("vision", "gpu-m")]
    assert plan([job(1, gpus=8)], [], SETTINGS).launches == [("vision", "gpu-l")]


def test_a_team_with_small_work_in_flight_gets_a_node_that_work_would_fill():
    full = [node(f"n{i}", gpus=1, free=0) for i in range(3)]
    three_running = [running(i) for i in range(3)]
    assert plan([*three_running, job(9)], full, SETTINGS).launches == [("vision", "gpu-m")]

    full = [node("n", gpus=8, free=0)]
    seven_running = [running(i) for i in range(7)]
    assert plan([*seven_running, job(9)], full, SETTINGS).launches == [("vision", "gpu-l")]


def test_a_big_job_does_not_inflate_the_node_of_a_small_one():
    # The 8-GPU job can never sit beside the 1-GPU job, so it says nothing about how big
    # a node the small job needs.
    full = [node("n", gpus=8, free=0)]
    assert plan([running(1, gpus=8), job(2, gpus=1)], full, SETTINGS).launches == [("vision", "gpu-s")]
    assert plan([job(1, gpus=1, at=0), job(2, gpus=8, at=1)], [], SETTINGS).launches == [
        ("vision", "gpu-s"),
        ("vision", "gpu-l"),
    ]


def test_a_burst_goes_on_large_nodes_and_shares_them():
    burst = [job(i) for i in range(20)]
    assert plan(burst, [], SETTINGS).launches == [("vision", "gpu-l")] * 3


def test_jobs_share_the_node_launched_for_an_earlier_job_in_the_same_pass():
    result = plan([job(1, gpus=2), job(2, gpus=2), job(3, gpus=2)], [], SETTINGS)
    assert result.launches == [("vision", "gpu-m"), ("vision", "gpu-m")]


def test_refused_type_is_replaced_by_a_smaller_one_never_a_larger_one():
    burst = [job(i) for i in range(8)]
    assert plan(burst, [], SETTINGS, unavailable={"gpu-l"}).launches == [("vision", "gpu-m")] * 2

    result = plan([job(1, gpus=1), job(2, team="nlp", gpus=8)], [], SETTINGS, unavailable={"gpu-s"})
    assert result.launches == [("nlp", "gpu-l")]  # the 1-GPU job waits instead of taking a gpu-m


# Limits and fairness ----------------------------------------------------------


def test_fleet_limit_is_respected():
    fleet = [node(f"n{i}", team="speech", free=0) for i in range(10)]
    assert plan([job(1)], fleet, replace(SETTINGS, max_nodes_per_team=10)).launches == []


def test_team_limit_is_respected_while_other_teams_can_still_launch():
    fleet = [node(f"n{i}", team="vision", free=0) for i in range(5)]
    result = plan([job(1, team="vision"), job(2, team="nlp")], fleet, SETTINGS)
    assert result.launches == [("nlp", "gpu-s")]


def test_within_a_team_priority_comes_before_age():
    queued = [job(1, priority="low", at=0), job(2, priority="normal", at=10), job(3, priority="high", at=20)]
    result = plan(queued, [node("a", gpus=1)], SETTINGS)
    assert result.starts == [(3, "a")]


def test_a_job_moves_up_one_priority_level_for_each_hour_it_has_waited():
    old_low, fresh_high = job(1, priority="low", at=0), job(2, priority="high", at=7000)
    one_free_gpu = [node("a", gpus=1)]

    assert plan([old_low, fresh_high], one_free_gpu, SETTINGS, now=7100).starts == [
        (2, "a")
    ]  # low is now normal
    assert plan([old_low, fresh_high], one_free_gpu, SETTINGS, now=7300).starts == [
        (1, "a")
    ]  # two hours: high, and older


def last_slot_contest() -> tuple[list[Job], list[Capacity]]:
    """Nine nodes are taken. Vision (4 nodes) and nlp (none) each want the tenth."""
    fleet = [node(f"v{i}", team="vision", free=0) for i in range(4)]
    fleet += [node(f"s{i}", team="speech", free=0) for i in range(5)]
    queued = [job(1, team="vision", priority="high", at=0), job(2, team="nlp", priority="low", at=50)]
    return queued, fleet


def test_fair_order_gives_the_last_slot_to_the_team_holding_least():
    queued, fleet = last_slot_contest()
    assert plan(queued, fleet, SETTINGS).launches == [("nlp", "gpu-s")]


def test_fifo_order_gives_the_last_slot_to_the_highest_priority_then_oldest_job():
    queued, fleet = last_slot_contest()
    fifo = replace(SETTINGS, queue_order="fifo", max_nodes_per_team=10)
    assert plan(queued, fleet, fifo).launches == [("vision", "gpu-s")]


# A slot for a team that holds nothing -----------------------------------------


def full_fleet(vision_busy: list[int]) -> list[Capacity]:
    """Ten nodes: eight of vision's with the given busy GPUs each, and two full ones of speech's."""
    fleet = [node(f"v{i}", gpus=8, free=8 - busy) for i, busy in enumerate(vision_busy)]
    return fleet + [node(f"s{i}", team="speech", free=0) for i in range(2)]


EIGHT_PER_TEAM = replace(SETTINGS, max_nodes_per_team=8)


def test_locked_out_team_is_given_an_empty_node_of_the_team_holding_the_most():
    fleet = full_fleet([8, 8, 8, 0, 8, 8, 8, 8])
    result = plan([job(1, team="platform")], fleet, EIGHT_PER_TEAM)

    assert result.retire == ["v3"]
    assert result.launches == [("platform", "gpu-s")]


def test_a_busy_node_is_not_taken_but_gets_no_new_jobs_so_that_it_drains():
    fleet = full_fleet([8, 8, 8, 3, 8, 8, 8, 8])  # v3 has five GPUs free
    result = plan([job(1, team="platform"), job(2, team="vision")], fleet, EIGHT_PER_TEAM)

    assert result.retire == []
    assert result.starts == []  # vision's job would have fitted on v3
    assert result.launches == []


def test_no_slot_is_taken_when_one_is_free_or_the_waiting_team_already_has_a_node():
    nine = full_fleet([8, 8, 8, 0, 8, 8, 8, 8])[1:]
    assert plan([job(1, team="platform")], nine, EIGHT_PER_TEAM).retire == []

    speech_wants_more = [job(1, team="speech", gpus=8)]
    assert plan(speech_wants_more, full_fleet([8, 8, 8, 0, 8, 8, 8, 8]), EIGHT_PER_TEAM).retire == []


def test_a_team_is_never_left_with_nothing_and_fifo_order_takes_nothing():
    one_each = [node(f"n{i}", team=f"team{i}", free=8) for i in range(10)]
    assert plan([job(1, team="platform")], one_each, EIGHT_PER_TEAM).retire == []

    fifo = replace(EIGHT_PER_TEAM, queue_order="fifo")
    assert plan([job(1, team="platform")], full_fleet([8, 8, 8, 0, 8, 8, 8, 8]), fifo).retire == []
