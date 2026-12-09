from __future__ import annotations

from broker.config import HOUR, MINUTE, Settings
from broker.simulation import Simulation

SETTINGS = Settings(start_time=0)  # the real provider behaviour: random boots, duds, outages

WORKLOAD = [
    (0, "vision", 1, 30 * MINUTE, "normal"),
    (2 * MINUTE, "speech", 8, 2 * HOUR, "normal"),
    (3 * MINUTE, "vision", 4, HOUR, "normal"),
    (5 * MINUTE, "nlp", 1, 60 * HOUR, "low"),  # long enough to lose its interruptible node
    (20 * MINUTE, "nlp", 2, 45 * MINUTE, "normal"),
    (50 * MINUTE, "vision", 1, 15 * MINUTE, "low"),
    (3 * HOUR, "speech", 8, HOUR, "normal"),
]


def snapshot(sim: Simulation) -> dict:
    return {
        "now": sim.clock.now(),
        "jobs": sim.broker.list_jobs(limit=1000)[0],
        "nodes": sim.broker.list_nodes(include_terminated=True),
        "invoice": sim.provider.invoice(),
    }


def run(path: str, restart_at: int | None) -> dict:
    sim = Simulation(path, SETTINGS)
    for at, team, gpus, seconds, priority in WORKLOAD:
        if restart_at is not None and at >= restart_at:
            with sim.transaction():
                sim.advance_to(restart_at)
            before = snapshot(sim)
            sim.close()

            sim = Simulation(path, SETTINGS)
            assert snapshot(sim) == before  # nothing lost, clock where it stopped
            restart_at = None
        with sim.transaction():
            sim.advance_to(at)
            sim.broker.submit(team, gpus, seconds, priority)
    with sim.transaction():
        sim.run_until_quiet()
    return snapshot(sim)


def test_restart_loses_nothing_and_the_run_continues_as_if_it_never_happened(tmp_path):
    uninterrupted = run(str(tmp_path / "a.db"), restart_at=None)
    restarted = run(str(tmp_path / "b.db"), restart_at=40 * MINUTE)  # jobs queued and running, nodes booting

    assert restarted == uninterrupted
    assert all(job.status == "succeeded" for job in restarted["jobs"])
    assert [job.interruptions for job in restarted["jobs"]] == [0, 0, 0, 1, 0, 0, 0]
    assert all(node.status == "terminated" for node in restarted["nodes"])


def test_nodes_keep_billing_across_a_restart(tmp_path):
    path = str(tmp_path / "broker.db")
    sim = Simulation(path, SETTINGS)
    with sim.transaction():
        sim.broker.submit("vision", 8, 10 * HOUR)
        sim.advance(HOUR)
    sim.close()

    sim = Simulation(path, SETTINGS)
    assert [node.status for node in sim.broker.list_nodes()] == ["ready"]
    assert sim.provider.invoice() == 8.50 * 1
    with sim.transaction():
        sim.advance(HOUR)
    assert sim.provider.invoice() == 8.50 * 2


def test_node_the_provider_has_and_we_do_not_know_is_terminated_at_start_up(tmp_path):
    path = str(tmp_path / "broker.db")
    sim = Simulation(path, SETTINGS)
    with sim.transaction():
        sim.provider.launch_node("gpu-l")  # as if we crashed before recording the launch
    sim.close()

    sim = Simulation(path, SETTINGS)
    assert sim.provider.alive() == set()
    assert sim.provider.invoice() == 8.50 * 10 / 60  # the minimum charge, then nothing more


def test_job_on_a_node_that_vanished_while_we_were_down_is_run_again(tmp_path):
    path = str(tmp_path / "broker.db")
    sim = Simulation(path, SETTINGS)
    with sim.transaction():
        job, _ = sim.broker.submit("vision", 1, HOUR)
        sim.advance(20 * MINUTE)
        assert sim.broker.get_job(job.id).status == "running"
        sim.provider.terminate_node(sim.broker.get_job(job.id).node_id)  # behind the broker's back
    sim.close()

    sim = Simulation(path, SETTINGS)
    requeued = sim.broker.get_job(job.id)
    assert (requeued.status, requeued.interruptions) == ("queued", 1)
    gone, replacement = sim.broker.list_nodes(include_terminated=True)
    assert (gone.status, gone.end_reason, replacement.status) == ("terminated", "lost", "launching")
    with sim.transaction():
        sim.run_until_quiet()
    assert sim.broker.get_job(job.id).status == "succeeded"


def test_an_error_inside_a_command_leaves_no_partial_state(tmp_path):
    sim = Simulation(str(tmp_path / "broker.db"), SETTINGS)
    try:
        with sim.transaction():
            sim.broker.submit("vision", 1, HOUR)
            sim.advance(HOUR)
            raise KeyboardInterrupt  # the process is stopped mid-command
    except KeyboardInterrupt:
        pass

    assert sim.clock.now() == 0
    assert sim.broker.list_jobs()[1] == 0
    assert sim.broker.list_nodes(include_terminated=True) == []
    assert sim.provider.invoice() == 0
