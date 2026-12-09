"""Cost report: what each team used, and who pays for the node time nobody used.

Because a node only ever serves one team, every second a node is billed belongs to exactly
one team. That team's bill is split in two:

  usage  GPU time its jobs ran, at the node's price per GPU
  idle   everything else its nodes cost: boot time, GPUs left empty, the wait before the
         reaper acts, the minimum charge, launches that never became ready

Time is whole seconds in the database, so the sums are exact; money is only derived here.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .config import Settings

_FOREVER = 2**62

# GPU time inside the window, priced at the node's rate per GPU. It is summed over runs,
# not jobs, so the time a job spent on a node that was taken away is counted and paid for.
_USAGE = """
    SELECT j.team,
           SUM(j.gpus * r.seconds) / 3600.0 AS gpu_hours,
           SUM(j.gpus * r.seconds * n.price_per_hour / n.gpus) / 3600.0 AS usage_cost
    FROM (
        SELECT job_id, node_id,
               MAX(0, MIN(COALESCE(ended_at, :now), :end) - MAX(started_at, :start)) AS seconds
        FROM runs
    ) r
    JOIN jobs j ON j.id = r.job_id
    JOIN nodes n ON n.id = r.node_id
    GROUP BY j.team
"""

# What the provider bills for each node inside the window: from launch until it is given
# back, but never less than the minimum charge.
_BILLED = """
    SELECT team,
           SUM(price_per_hour * MAX(0,
               MIN(MAX(COALESCE(terminated_at, :now), launched_at + :min_billing), :end)
               - MAX(launched_at, :start)
           )) / 3600.0 AS billed
    FROM nodes
    GROUP BY team
"""


@dataclass(frozen=True)
class TeamCost:
    team: str
    gpu_hours: float
    usage_cost: float
    idle_cost: float

    @property
    def total_cost(self) -> float:
        return self.usage_cost + self.idle_cost


def cost_report(
    conn: sqlite3.Connection,
    settings: Settings,
    now: int,
    start: int | None = None,
    end: int | None = None,
) -> list[TeamCost]:
    """Cost per team for the window [start, end). With no bounds it is everything owed so far."""
    window = {
        "now": now,
        "start": 0 if start is None else start,
        "end": _FOREVER if end is None else end,
        "min_billing": settings.min_billing,
    }
    usage = {row["team"]: row for row in conn.execute(_USAGE, window)}
    report = []
    for row in conn.execute(_BILLED, window):
        used = usage.get(row["team"])
        usage_cost = used["usage_cost"] if used else 0.0
        report.append(
            TeamCost(
                team=row["team"],
                gpu_hours=used["gpu_hours"] if used else 0.0,
                usage_cost=usage_cost,
                idle_cost=row["billed"] - usage_cost,
            )
        )
    return sorted(report, key=lambda cost: cost.team)
