from __future__ import annotations

from pathlib import Path

import pytest

from broker.config import HOUR, MINUTE, Settings
from broker.replay import POLICIES, parse_time, percentile, read_trace, replay, summarise

TRACE = str(Path(__file__).parents[2] / "data" / "01a_trace.csv")


def write_trace(tmp_path, *lines: str) -> str:
    path = tmp_path / "trace.csv"
    header = "submitted_at,team,gpus,estimated_minutes,actual_minutes,priority,outcome"
    path.write_text("\n".join([header, *lines]) + "\n")
    return str(path)


def peak_overlap(intervals: list[tuple[int, int, int]]) -> int:
    """Largest total weight of (start, end, weight) intervals that are open at the same time."""
    changes = sorted(
        [(start, weight) for start, _, weight in intervals] + [(end, -weight) for _, end, weight in intervals]
    )
    peak = current = 0
    for _, change in changes:  # at equal times the negative change sorts first: an end frees room for a start
        current += change
        peak = max(peak, current)
    return peak


# Reading the trace ------------------------------------------------------------


def test_timestamps_are_read_as_utc_whatever_offset_they_carry():
    utc = parse_time("2025-03-05T06:11:21Z")
    assert parse_time("2025-03-05T07:11:21+01:00") == utc
    assert parse_time("2025-03-04T23:11:21-07:00") == utc
    assert parse_time("2025-03-05T06:11:21") == utc  # no offset means UTC


def test_rows_are_put_in_the_order_they_were_really_submitted(tmp_path):
    path = write_trace(
        tmp_path,
        "2025-03-03T09:00:00Z,vision,1,30,30,normal,succeeded",
        "2025-03-03T09:30:00+01:00,nlp,1,30,30,normal,succeeded",  # 08:30 UTC: earlier than the row above
        "2025-03-03T08:45:00Z,speech,8,60,60,normal,succeeded",
    )
    assert [row.team for row in read_trace(path)] == ["nlp", "speech", "vision"]


def test_repeated_rows_become_one_job_and_impossible_rows_are_rejected(tmp_path):
    path = write_trace(
        tmp_path,
        "2025-03-03T09:00:00Z,vision,1,30,30,normal,succeeded",
        "2025-03-03T09:00:00Z,vision,1,30,30,normal,succeeded",
        "2025-03-03T10:00:00+01:00,vision,1,30,30,normal,succeeded",  # the same moment, written differently
        "2025-03-03T09:00:00Z,vision,1,30,45,normal,succeeded",  # same time, different job
        "2025-03-03T09:05:00Z,nlp,3,60,55,normal,succeeded",
        "2025-03-03T09:06:00Z,nlp,16,120,100,normal,succeeded",
    )
    result = replay(read_trace(path), Settings())

    assert result.submitted == 2
    assert result.duplicates == 2
    assert [(row.gpus, row.line) for row, _ in result.rejected] == [(3, 6), (16, 7)]


def test_jobs_end_when_and_how_the_trace_says(tmp_path):
    path = write_trace(
        tmp_path,
        "2025-03-03T09:00:00Z,vision,1,30,45,normal,succeeded",
        "2025-03-03T09:00:00Z,nlp,2,240,3,normal,failed",
        "2025-03-03T09:00:00Z,speech,8,60,10,low,cancelled",
    )
    sim = replay(read_trace(path), Settings()).sim
    jobs = {job.team: job for job in sim.broker.list_jobs()[0]}

    assert (
        jobs["vision"].status == "succeeded"
        and jobs["vision"].finished_at - jobs["vision"].started_at == 45 * MINUTE
    )
    assert jobs["nlp"].status == "failed" and jobs["nlp"].finished_at - jobs["nlp"].started_at == 3 * MINUTE
    assert (
        jobs["speech"].status == "cancelled"
        and jobs["speech"].finished_at - jobs["speech"].started_at == 10 * MINUTE
    )


def test_replay_can_stop_part_way_and_leave_work_in_progress(tmp_path):
    path = write_trace(
        tmp_path,
        "2025-03-03T09:00:00Z,vision,1,30,45,normal,succeeded",
        "2025-03-03T11:00:00Z,vision,1,30,45,normal,succeeded",
    )
    stop = parse_time("2025-03-03T09:20:00Z")
    result = replay(read_trace(path), Settings(), until=stop)

    assert result.submitted == 1
    assert result.sim.clock.now() == stop
    assert [job.status for job in result.sim.broker.list_jobs()[0]] == ["running"]


def test_percentile_is_nearest_rank():
    values = list(range(1, 101))
    assert (percentile(values, 50), percentile(values, 95), percentile(values, 100)) == (50, 95, 100)
    assert percentile([7], 95) == 7
    assert percentile([1, 2, 3, 4], 50) == 2


# The real trace ---------------------------------------------------------------


@pytest.fixture(scope="module", params=sorted(POLICIES))
def week(request):
    return replay(read_trace(TRACE), POLICIES[request.param])


def test_the_whole_trace_is_accounted_for(week):
    assert (week.submitted, week.duplicates, len(week.rejected)) == (478, 14, 2)
    statuses = dict(week.sim.conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status"))
    assert statuses == {"succeeded": 432, "failed": 30, "cancelled": 16}
    assert week.sim.broker.list_nodes() == []  # every node was given back


def test_no_node_ever_holds_two_teams_or_more_jobs_than_it_has_gpus(week):
    conn = week.sim.conn
    strangers = "SELECT COUNT(*) FROM runs r JOIN jobs j ON j.id = r.job_id JOIN nodes n ON n.id = r.node_id"
    assert conn.execute(f"{strangers} WHERE n.team != j.team").fetchone()[0] == 0
    for node_id, gpus in conn.execute("SELECT id, gpus FROM nodes").fetchall():
        runs = conn.execute(
            "SELECT r.started_at, r.ended_at, j.gpus FROM runs r JOIN jobs j ON j.id = r.job_id"
            " WHERE r.node_id = ?",
            (node_id,),
        ).fetchall()
        assert peak_overlap([tuple(run) for run in runs]) <= gpus


def test_interruptible_nodes_are_used_and_no_job_loses_a_node_twice(week):
    conn = week.sim.conn
    on_cheap_nodes = conn.execute(
        "SELECT DISTINCT j.priority FROM runs r JOIN jobs j ON j.id = r.job_id"
        " JOIN nodes n ON n.id = r.node_id WHERE n.interruptible"
    ).fetchall()
    assert "low" in [row[0] for row in on_cheap_nodes]
    assert conn.execute("SELECT MAX(interruptions) FROM jobs").fetchone()[0] == 1
    # after losing a node, a job only ever runs on normal nodes
    second_chances = conn.execute(
        "SELECT COUNT(*) FROM runs r JOIN jobs j ON j.id = r.job_id JOIN nodes n ON n.id = r.node_id"
        " WHERE j.interruptions > 0 AND n.interruptible"
        " AND r.started_at > (SELECT MIN(started_at) FROM runs WHERE job_id = j.id)"
    ).fetchone()[0]
    assert second_chances == 0


def test_never_more_than_ten_nodes_alive(week):
    lives = week.sim.conn.execute("SELECT launched_at, terminated_at, 1 FROM nodes").fetchall()
    assert peak_overlap([tuple(life) for life in lives]) <= 10


def test_summary_adds_up(week):
    summary = summarise(week.sim)
    everyone = summary[-1]

    assert everyone.team == "all" and everyone.jobs == 478
    assert sum(team.jobs for team in summary[:-1]) == 478
    assert everyone.cost.total_cost == pytest.approx(week.sim.provider.invoice())
    # The trace fixes 2,092.4 GPU-hours of work. A job that loses its node runs part of it twice.
    lost = week.sim.conn.execute(
        "SELECT SUM(j.gpus * (r.ended_at - r.started_at)) / 3600.0 FROM runs r JOIN jobs j ON j.id = r.job_id"
        " JOIN nodes n ON n.id = r.node_id WHERE n.end_reason = 'reclaimed' AND r.ended_at = n.terminated_at"
    ).fetchone()[0]
    assert lost > 0
    assert everyone.cost.gpu_hours == pytest.approx(2092.4 + lost, abs=0.1)
    assert everyone.wait_p50 <= everyone.wait_p90 <= everyone.wait_p95 <= everyone.wait_max < 12 * HOUR


def test_replay_is_repeatable():
    rows = read_trace(TRACE)
    first, second = summarise(replay(rows, Settings()).sim), summarise(replay(rows, Settings()).sim)
    assert first == second
