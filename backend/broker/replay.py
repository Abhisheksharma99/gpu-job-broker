"""Replay a trace of submissions through the simulation and report waits and cost.

python -m broker.replay ../data/01a_trace.csv
python -m broker.replay ../data/01a_trace.csv --compare
"""

from __future__ import annotations

import argparse
import csv
import math
import os
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from .broker import InvalidJob
from .config import MINUTE, Settings
from .costs import TeamCost, cost_report
from .simulation import Simulation

POLICIES = {
    "fair": Settings(),
    "fifo": Settings(queue_order="fifo", max_nodes_per_team=Settings.max_nodes),
}
START_WITHIN = 10 * MINUTE  # what the ML engineers asked for


@dataclass(frozen=True)
class TraceRow:
    line: int
    submitted_at: int  # seconds since the epoch, UTC
    team: str
    gpus: int
    estimated_seconds: int
    actual_seconds: int
    priority: str
    outcome: str

    @property
    def key(self) -> str:
        """Identical rows get the same key, so a repeated row is treated as a client retry.

        The team is not part of the key because the broker already keeps keys per team.
        """
        return (
            f"trace/{self.submitted_at}/{self.gpus}/{self.estimated_seconds}"
            f"/{self.actual_seconds}/{self.priority}/{self.outcome}"
        )


def parse_time(text: str) -> int:
    """ISO 8601 to epoch seconds. A timestamp with no offset is UTC, as the brief says."""
    moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def read_trace(path: str) -> list[TraceRow]:
    """All rows of the trace in the order they were really submitted."""
    with open(path, newline="") as handle:
        rows = [
            TraceRow(
                line=line,
                submitted_at=parse_time(record["submitted_at"]),
                team=record["team"].strip(),
                gpus=int(record["gpus"]),
                estimated_seconds=int(record["estimated_minutes"]) * MINUTE,
                actual_seconds=int(record["actual_minutes"]) * MINUTE,
                priority=record["priority"].strip(),
                outcome=record["outcome"].strip(),
            )
            for line, record in enumerate(csv.DictReader(handle), start=2)
        ]
    return sorted(rows, key=lambda row: (row.submitted_at, row.line))


@dataclass
class Replay:
    sim: Simulation
    submitted: int
    duplicates: int
    rejected: list[tuple[TraceRow, str]]


def replay(
    rows: list[TraceRow], settings: Settings, db_path: str = ":memory:", until: int | None = None
) -> Replay:
    """Submit every row at its own time, then run until all work is done (or stop at `until`)."""
    sim = Simulation(db_path, settings)
    result = Replay(sim, submitted=0, duplicates=0, rejected=[])
    with sim.transaction():
        for row in rows:
            if until is not None and row.submitted_at > until:
                break
            sim.advance_to(row.submitted_at)
            try:
                job, created = sim.broker.submit(
                    row.team, row.gpus, row.estimated_seconds, row.priority, row.key
                )
            except InvalidJob as error:
                result.rejected.append((row, str(error)))
                continue
            if created:
                sim.set_outcome(job.id, row.actual_seconds, row.outcome)
                result.submitted += 1
            else:
                result.duplicates += 1
        if until is None:
            sim.run_until_quiet()
        else:
            sim.advance_to(until)
    return result


def percentile(ordered: list[int], p: float) -> int:
    """Nearest-rank percentile of an ascending list: the smallest value with p% at or below it."""
    return ordered[max(1, math.ceil(p / 100 * len(ordered))) - 1]


@dataclass(frozen=True)
class TeamSummary:
    team: str
    jobs: int
    wait_p50: int
    wait_p90: int
    wait_p95: int
    wait_max: int
    started_in_time: float  # share of jobs that started within START_WITHIN
    cost: TeamCost


def summarise(sim: Simulation) -> list[TeamSummary]:
    """One line per team and a final line for everyone. Wait = start time - submit time."""
    waits: dict[str, list[int]] = {}
    for team, wait in sim.conn.execute(
        # the wait is to the first start; a job that lost its node has later starts as well
        "SELECT j.team, MIN(r.started_at) - j.submitted_at FROM jobs j JOIN runs r ON r.job_id = j.id"
        " GROUP BY j.id ORDER BY 2"
    ):
        waits.setdefault(team, []).append(wait)
        waits.setdefault("all", []).append(wait)

    costs = {cost.team: cost for cost in cost_report(sim.conn, sim.settings, sim.clock.now())}
    costs["all"] = TeamCost(
        "all",
        sum(c.gpu_hours for c in costs.values()),
        sum(c.usage_cost for c in costs.values()),
        sum(c.idle_cost for c in costs.values()),
    )
    teams = sorted(team for team in waits if team != "all") + ["all"]
    return [
        TeamSummary(
            team=team,
            jobs=len(waits[team]),
            wait_p50=percentile(waits[team], 50),
            wait_p90=percentile(waits[team], 90),
            wait_p95=percentile(waits[team], 95),
            wait_max=waits[team][-1],
            started_in_time=sum(w <= START_WITHIN for w in waits[team]) / len(waits[team]),
            cost=costs[team],
        )
        for team in teams
    ]


def format_summary(summary: list[TeamSummary]) -> str:
    lines = [
        "team       jobs   wait p50    p90    p95     max  <=10min  GPU-hours   usage $    idle $   total $",
    ]
    for s in summary:
        minutes = [f"{w / MINUTE:7.1f}" for w in (s.wait_p50, s.wait_p90, s.wait_p95, s.wait_max)]
        lines.append(
            f"{s.team:9s} {s.jobs:5d}    {minutes[0]}{minutes[1]}{minutes[2]}{minutes[3]:>8s}"
            f"   {s.started_in_time:5.0%}  {s.cost.gpu_hours:9.1f} {s.cost.usage_cost:9.2f}"
            f" {s.cost.idle_cost:9.2f} {s.cost.total_cost:9.2f}"
        )
    return "\n".join(lines)


def format_fleet(sim: Simulation) -> str:
    count = sim.conn.execute
    by_type = count("SELECT type, COUNT(*) FROM nodes GROUP BY type ORDER BY type").fetchall()
    launched = ", ".join(f"{number} {node_type}" for node_type, number in by_type)
    never_booted = count("SELECT COUNT(*) FROM nodes WHERE ready_at IS NULL").fetchone()[0]
    interruptible = count("SELECT COUNT(*) FROM nodes WHERE interruptible").fetchone()[0]
    reclaimed = count("SELECT COUNT(*) FROM nodes WHERE end_reason = 'reclaimed'").fetchone()[0]
    rerun = count("SELECT COUNT(*) FROM jobs WHERE interruptions > 0").fetchone()[0]
    return (
        f"nodes launched: {launched}; {never_booted} never became ready\n"
        f"interruptible nodes: {interruptible}, of which {reclaimed} were taken back;"
        f" {rerun} jobs had to start again"
    )


def describe(name: str, settings: Settings) -> str:
    cheap = "/".join(settings.interruptible_priorities) or "no"
    return (
        f"policy {name}: {settings.queue_order} order, at most {settings.max_nodes_per_team} nodes per team,"
        f" idle timeout {settings.idle_timeout // MINUTE} min, interruptible nodes for {cheap} jobs,"
        f" provider seed {settings.seed}"
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("trace", help="path to the trace CSV")
    parser.add_argument("--policy", choices=sorted(POLICIES), default="fair")
    parser.add_argument("--compare", action="store_true", help="run every policy and print them together")
    parser.add_argument("--idle-minutes", type=int, help="override the idle timeout")
    parser.add_argument("--team-cap", type=int, help="override the per-team node limit")
    parser.add_argument("--on-demand-only", action="store_true", help="never use interruptible nodes")
    parser.add_argument("--seed", type=int, help="seed for the fake provider's weather")
    parser.add_argument("--db", default=":memory:", help="write the run to this SQLite file")
    parser.add_argument("--until", help="stop at this time (ISO 8601) and leave the rest unfinished")
    args = parser.parse_args(argv)

    if args.db != ":memory:" and os.path.exists(args.db):
        parser.error(f"{args.db} already exists; a replay needs a new database")

    rows = read_trace(args.trace)
    for index, name in enumerate(sorted(POLICIES) if args.compare else [args.policy]):
        settings = POLICIES[name]
        if args.idle_minutes is not None:
            settings = replace(settings, idle_timeout=args.idle_minutes * MINUTE)
        if args.team_cap is not None:
            settings = replace(settings, max_nodes_per_team=args.team_cap)
        if args.on_demand_only:
            settings = replace(settings, interruptible_priorities=())
        if args.seed is not None:
            settings = replace(settings, seed=args.seed)

        result = replay(rows, settings, args.db, parse_time(args.until) if args.until else None)
        if index == 0:
            print(f"{args.trace}: {len(rows)} rows, {result.submitted} jobs accepted")
            print(f"  {result.duplicates} repeated rows merged with their first occurrence")
            for row, reason in result.rejected:
                print(f"  line {row.line} rejected: {reason}")
        print(f"\n{describe(name, settings)}")
        print(format_summary(summarise(result.sim)))
        print(format_fleet(result.sim))
        result.sim.close()


if __name__ == "__main__":
    main()
