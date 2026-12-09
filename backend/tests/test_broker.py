from __future__ import annotations

from dataclasses import replace

import pytest

from broker.broker import IdempotencyConflict, InvalidJob, InvalidTransition, JobNotFound
from broker.config import HOUR, MINUTE
from broker.costs import cost_report
from broker.simulation import Simulation

BOOT = 5 * MINUTE  # the calm provider's fixed boot time


def status(sim: Simulation, job_id: int) -> str:
    return sim.broker.get_job(job_id).status


def alive(sim: Simulation) -> list[str]:
    return [f"{node.type}:{node.team}:{node.status}" for node in sim.broker.list_nodes()]


# Submitting -----------------------------------------------------------------


def test_submitted_job_is_queued_and_a_node_is_launched_for_it(sim):
    job, created = sim.broker.submit("vision", 2, HOUR, "normal")

    assert created and job.status == "queued" and job.submitted_at == 0
    assert alive(sim) == ["gpu-m:vision:launching"]


def test_same_client_key_twice_creates_one_job(sim):
    first, created_first = sim.broker.submit("vision", 1, HOUR, client_key="abc")
    second, created_second = sim.broker.submit("vision", 1, HOUR, client_key="abc")

    assert created_first and not created_second
    assert first.id == second.id
    assert sim.broker.list_jobs()[1] == 1


def test_client_key_reused_for_a_different_job_is_refused(sim):
    sim.broker.submit("vision", 1, HOUR, client_key="abc")
    with pytest.raises(IdempotencyConflict):
        sim.broker.submit("vision", 8, HOUR, client_key="abc")


def test_client_keys_belong_to_a_team(sim):
    a, _ = sim.broker.submit("vision", 1, HOUR, client_key="abc")
    b, created = sim.broker.submit("nlp", 1, HOUR, client_key="abc")
    assert created and a.id != b.id


def test_jobs_without_a_key_are_never_merged(sim):
    a, _ = sim.broker.submit("vision", 1, HOUR)
    b, _ = sim.broker.submit("vision", 1, HOUR)
    assert a.id != b.id


@pytest.mark.parametrize(
    "team, gpus, seconds, priority",
    [("vision", 3, HOUR, "normal"), ("vision", 16, HOUR, "normal"), ("vision", 1, 0, "normal"),
     ("vision", 1, HOUR, "urgent"), ("", 1, HOUR, "normal")],
)  # fmt: skip
def test_invalid_submissions_are_rejected_and_leave_nothing_behind(sim, team, gpus, seconds, priority):
    with pytest.raises(InvalidJob):
        sim.broker.submit(team, gpus, seconds, priority)
    assert sim.broker.list_jobs()[1] == 0
    assert alive(sim) == []


# Lifecycle ------------------------------------------------------------------


def test_job_runs_when_its_node_is_ready_and_ends_at_its_estimate(sim):
    job, _ = sim.broker.submit("vision", 1, HOUR)

    sim.advance(BOOT - 1)
    assert status(sim, job.id) == "queued"
    sim.advance(1)
    running = sim.broker.get_job(job.id)
    assert running.status == "running" and running.started_at == BOOT and running.node_id is not None

    sim.advance(HOUR - 1)
    assert status(sim, job.id) == "running"
    sim.advance(1)
    done = sim.broker.get_job(job.id)
    assert done.status == "succeeded" and done.finished_at == BOOT + HOUR


def test_simulated_truth_overrides_the_estimate(sim):
    job, _ = sim.broker.submit("vision", 1, HOUR)
    sim.set_outcome(job.id, actual_seconds=7 * MINUTE, outcome="failed")

    sim.advance(BOOT + 7 * MINUTE)
    done = sim.broker.get_job(job.id)
    assert done.status == "failed" and done.finished_at == BOOT + 7 * MINUTE


def test_completion_can_be_reported_by_a_call(sim):
    job, _ = sim.broker.submit("vision", 1, HOUR)
    sim.advance(BOOT + 10 * MINUTE)

    assert sim.broker.complete(job.id, "failed").status == "failed"
    sim.advance(2 * HOUR)
    assert status(sim, job.id) == "failed"  # the clock does not end it a second time


def test_only_a_running_job_can_be_completed(sim):
    job, _ = sim.broker.submit("vision", 1, HOUR)
    with pytest.raises(InvalidTransition):
        sim.broker.complete(job.id, "succeeded")


def test_cancelling_a_queued_job_means_it_never_runs(sim):
    job, _ = sim.broker.submit("vision", 1, HOUR)
    cancelled = sim.broker.cancel(job.id)

    assert cancelled.status == "cancelled" and cancelled.started_at is None
    sim.advance(HOUR)
    assert status(sim, job.id) == "cancelled"


def test_cancelling_a_running_job_frees_its_gpus_for_the_next_one(sim):
    first, _ = sim.broker.submit("vision", 4, HOUR)
    sim.advance(BOOT)
    second, _ = sim.broker.submit("vision", 4, HOUR)
    assert status(sim, second.id) == "queued"

    sim.broker.cancel(first.id)

    assert status(sim, first.id) == "cancelled"
    waiting = sim.broker.get_job(second.id)
    assert waiting.status == "running" and waiting.node_id == sim.broker.get_job(first.id).node_id


def test_cancel_is_repeatable_but_a_finished_job_cannot_be_cancelled(sim):
    job, _ = sim.broker.submit("vision", 1, HOUR)
    sim.broker.cancel(job.id)
    assert sim.broker.cancel(job.id).status == "cancelled"

    done, _ = sim.broker.submit("vision", 1, HOUR)
    sim.advance(BOOT + HOUR)
    with pytest.raises(InvalidTransition):
        sim.broker.cancel(done.id)


def test_unknown_job(sim):
    with pytest.raises(JobNotFound):
        sim.broker.get_job(999)


# Placement ------------------------------------------------------------------


def test_jobs_of_one_team_share_a_node_and_teams_never_share(sim):
    a, _ = sim.broker.submit("vision", 2, HOUR)
    sim.advance(BOOT)
    b, _ = sim.broker.submit("vision", 2, HOUR)
    c, _ = sim.broker.submit("nlp", 1, HOUR)

    assert sim.broker.get_job(b.id).node_id == sim.broker.get_job(a.id).node_id
    assert status(sim, c.id) == "queued"  # two GPUs are free on vision's node, but not for nlp
    assert alive(sim) == ["gpu-m:vision:ready", "gpu-s:nlp:launching"]


def test_fleet_never_exceeds_ten_nodes(calm):
    sim = Simulation(":memory:", replace(calm, max_nodes_per_team=10))
    jobs = [sim.broker.submit(team, 8, HOUR)[0] for team in ("vision", "nlp", "speech") for _ in range(6)]

    assert len(alive(sim)) == 10
    sim.run_until_quiet()
    assert all(status(sim, job.id) == "succeeded" for job in jobs)
    assert alive(sim) == []


def test_team_holding_nothing_gets_a_slot_from_the_team_holding_the_most(calm):
    sim = Simulation(":memory:", replace(calm, max_nodes=3, max_nodes_per_team=3))
    for hours in (1, 2, 3):
        sim.broker.submit("vision", 8, hours * HOUR)
    backlog, _ = sim.broker.submit("vision", 8, HOUR)  # vision wants a fourth node; the fleet is full
    sim.advance(BOOT)

    outsider, _ = sim.broker.submit("platform", 1, HOUR)
    sim.advance(HOUR - 1)
    assert status(sim, outsider.id) == "queued" and len(alive(sim)) == 3  # no running job is disturbed

    sim.advance(1)  # vision's one-hour job ends: its node goes to platform, not to vision's backlog
    assert alive(sim) == ["gpu-l:vision:ready", "gpu-l:vision:ready", "gpu-s:platform:launching"]
    assert status(sim, backlog.id) == "queued"
    handed_over = [n for n in sim.broker.list_nodes(include_terminated=True) if n.status == "terminated"]
    assert [n.end_reason for n in handed_over] == ["handed_over"]

    sim.advance(BOOT)
    assert status(sim, outsider.id) == "running"


# Idle reaper ----------------------------------------------------------------


def test_node_is_given_back_after_the_idle_timeout_and_not_before(calm):
    sim = Simulation(":memory:", replace(calm, idle_timeout=15 * MINUTE))
    sim.broker.submit("vision", 1, HOUR)
    sim.advance(BOOT + HOUR)

    sim.advance(15 * MINUTE - 1)
    assert alive(sim) == ["gpu-s:vision:ready"]
    sim.advance(1)
    assert alive(sim) == []
    [node] = sim.broker.list_nodes(include_terminated=True)
    assert node.end_reason == "idle" and node.terminated_at == BOOT + HOUR + 15 * MINUTE


def test_idle_node_is_reused_instead_of_launching_another(sim):
    sim.broker.submit("vision", 1, HOUR)
    sim.advance(BOOT + HOUR + 5 * MINUTE)  # idle for five of its ten minutes

    again, _ = sim.broker.submit("vision", 1, HOUR)

    assert status(sim, again.id) == "running"
    assert len(sim.broker.list_nodes(include_terminated=True)) == 1
    sim.advance(HOUR + 9 * MINUTE)
    assert alive(sim) == ["gpu-s:vision:ready"]  # the idle countdown started again


def test_node_is_not_given_back_inside_its_paid_minimum(calm):
    sim = Simulation(":memory:", replace(calm, idle_timeout=1 * MINUTE))
    job, _ = sim.broker.submit("vision", 1, HOUR)
    sim.set_outcome(job.id, actual_seconds=1 * MINUTE, outcome="failed")

    sim.advance(BOOT + 1 * MINUTE + 1 * MINUTE)  # idle for the full timeout, but only 7 minutes old
    assert alive(sim) == ["gpu-s:vision:ready"]
    sim.advance_to(10 * MINUTE)
    assert alive(sim) == []


# Provider failures ----------------------------------------------------------


def test_launch_that_never_becomes_ready_is_replaced(calm):
    sim = Simulation(":memory:", calm)
    sim.provider._settings = replace(calm, dud_rate=1.0)  # the first launch is a dud
    job, _ = sim.broker.submit("vision", 1, HOUR)
    sim.provider._settings = calm

    sim.advance(9 * MINUTE)  # the launch timeout
    dud, replacement = sim.broker.list_nodes(include_terminated=True)
    assert (dud.status, dud.end_reason) == ("terminated", "launch_timeout")
    assert replacement.status == "launching"

    sim.advance(BOOT)
    assert status(sim, job.id) == "running"
    assert sim.broker.get_job(job.id).started_at == 9 * MINUTE + BOOT


def test_capacity_outage_delays_the_job_but_the_broker_keeps_working(sim, monkeypatch):
    outage_ends = 20 * MINUTE
    monkeypatch.setattr(sim.provider, "_in_outage", lambda node_type, interruptible, now: now < outage_ends)

    blocked, _ = sim.broker.submit("vision", 1, HOUR)
    assert status(sim, blocked.id) == "queued" and alive(sim) == []

    sim.advance(10 * MINUTE)  # retries at 1, 3 and 7 minutes were refused too
    other, _ = sim.broker.submit("vision", 1, HOUR)
    sim.broker.cancel(other.id)
    assert status(sim, other.id) == "cancelled" and status(sim, blocked.id) == "queued"

    sim.run_until_quiet()
    done = sim.broker.get_job(blocked.id)
    assert done.status == "succeeded"
    assert done.started_at == 30 * MINUTE + BOOT  # first retry after the outage: 1+2+4+8+15 minutes


def test_refused_launches_back_off_exponentially(sim, monkeypatch):
    attempts = []

    def always_out(node_type, interruptible, now):
        attempts.append(now // MINUTE)
        return True

    monkeypatch.setattr(sim.provider, "_in_outage", always_out)
    sim.broker.submit("vision", 1, HOUR)
    sim.advance(HOUR)

    assert attempts == [0, 1, 3, 7, 15, 30, 45, 60]


def test_outage_of_one_type_does_not_block_another(sim, monkeypatch):
    monkeypatch.setattr(
        sim.provider, "_in_outage", lambda node_type, interruptible, now: node_type == "gpu-s"
    )
    small, _ = sim.broker.submit("vision", 1, HOUR)
    large, _ = sim.broker.submit("speech", 8, HOUR)

    sim.advance(BOOT)
    assert status(sim, large.id) == "running"
    assert status(sim, small.id) == "queued"


# Interruptible nodes ----------------------------------------------------------


def cheap_for_low(calm) -> Simulation:
    return Simulation(":memory:", replace(calm, interruptible_priorities=("low",)))


def take_back_at(sim: Simulation, when: int) -> None:
    """Fix the moment the provider reclaims the interruptible nodes that exist now."""
    sim.conn.execute("UPDATE provider_nodes SET reclaim_at = ? WHERE reclaim_at IS NOT NULL", (when,))


def test_low_priority_job_runs_on_an_interruptible_node_at_35_percent(calm):
    sim = cheap_for_low(calm)
    sim.broker.submit("vision", 4, HOUR, "low")
    sim.broker.submit("nlp", 4, HOUR, "normal")
    cheap, normal = sim.broker.list_nodes()

    assert (cheap.team, cheap.interruptible, cheap.price_per_hour) == (
        "vision",
        1,
        pytest.approx(4.50 * 0.35),
    )
    assert (normal.team, normal.interruptible, normal.price_per_hour) == ("nlp", 0, 4.50)


def test_job_on_a_reclaimed_node_goes_back_to_the_queue_and_reruns_on_a_normal_node(calm):
    sim = cheap_for_low(calm)
    job, _ = sim.broker.submit("vision", 1, HOUR, "low")
    take_back_at(sim, 40 * MINUTE)

    sim.advance(38 * MINUTE)  # the notice: the job keeps running, but the node takes nothing new
    assert status(sim, job.id) == "running" and sim.broker.list_nodes()[0].draining
    second, _ = sim.broker.submit("vision", 1, HOUR, "low")
    assert sim.broker.get_job(second.id).node_id is None

    sim.advance(2 * MINUTE)  # taken back
    requeued = sim.broker.get_job(job.id)
    assert (requeued.status, requeued.interruptions, requeued.submitted_at) == ("queued", 1, 0)
    assert requeued.node_id is None and requeued.started_at is None
    lost, _, replacement = sim.broker.list_nodes(include_terminated=True)
    assert (lost.status, lost.end_reason) == ("terminated", "reclaimed")
    assert (replacement.interruptible, replacement.status) == (0, "launching")

    sim.run_until_quiet()
    done = sim.broker.get_job(job.id)
    assert done.status == "succeeded"
    assert done.finished_at - done.started_at == HOUR  # it started again from the beginning
    assert done.started_at == 40 * MINUTE + BOOT
    assert done.node_id == replacement.id


def test_time_on_a_node_that_was_taken_back_is_still_counted_and_paid_for(calm):
    sim = cheap_for_low(calm)
    sim.broker.submit("vision", 1, HOUR, "low")
    take_back_at(sim, 35 * MINUTE)
    sim.run_until_quiet()
    [vision] = cost_report(sim.conn, sim.settings, sim.clock.now())

    # 30 minutes lost on the interruptible node (5 to 35), then the full hour on a normal one
    assert vision.gpu_hours == pytest.approx(1.5)
    assert vision.usage_cost == pytest.approx(0.5 * 0.35 + 1.0)
    assert sum(t.total_cost for t in [vision]) == pytest.approx(sim.provider.invoice())


def test_node_reclaimed_while_idle_or_booting_disturbs_nothing(calm):
    sim = cheap_for_low(calm)
    sim.broker.submit("vision", 1, HOUR, "low")
    take_back_at(sim, 3 * MINUTE)  # before it is even ready
    sim.run_until_quiet()

    [job] = sim.broker.list_jobs()[0]
    assert (job.status, job.interruptions) == ("succeeded", 0)
    assert [n.end_reason for n in sim.broker.list_nodes(include_terminated=True)] == ["reclaimed", "idle"]
