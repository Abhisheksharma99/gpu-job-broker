"""Provider facts from the brief and the policy values we chose.

Durations are whole seconds. Prices are dollars per node-hour.
"""

from __future__ import annotations

from dataclasses import dataclass

MINUTE = 60
HOUR = 60 * MINUTE

JOB_SIZES = (1, 2, 4, 8)
PRIORITIES = ("high", "normal", "low")  # the order in which a team's own queue is served


@dataclass(frozen=True)
class NodeType:
    name: str
    gpus: int
    price_per_hour: float


# Smallest first. The scheduler relies on this order.
NODE_TYPES = (
    NodeType("gpu-s", 1, 1.00),
    NodeType("gpu-m", 4, 4.50),
    NodeType("gpu-l", 8, 8.50),
)


@dataclass(frozen=True)
class Settings:
    # Policy: ours to choose. The README explains each value.
    queue_order: str = "fair"  # "fair" = least-served team first, "fifo" = one global queue
    max_nodes_per_team: int = 8
    priority_aging: int = 60 * MINUTE  # a waiting job moves up one priority level per this long
    # Jobs of these priorities may be put on interruptible nodes. Empty means never.
    interruptible_priorities: tuple[str, ...] = ("low",)
    idle_timeout: int = 5 * MINUTE
    launch_timeout: int = 9 * MINUTE
    backoff_base: int = 1 * MINUTE
    backoff_max: int = 15 * MINUTE

    # Provider facts stated in the brief.
    max_nodes: int = 10
    min_billing: int = 10 * MINUTE
    boot_seconds: tuple[int, int] = (4 * MINUTE, 8 * MINUTE)
    dud_rate: float = 0.03
    dud_reported_after: int = 15 * MINUTE
    interruptible_price: float = 0.35  # as a fraction of the normal price
    reclaim_notice: int = 2 * MINUTE

    # Fake-provider behaviour the brief leaves open.
    outage_rate: float = 0.05  # chance that one (node type, hour) contains a capacity outage
    outage_seconds: tuple[int, int] = (10 * MINUTE, 30 * MINUTE)
    reclaim_rate: float = 0.05  # chance per node-hour that an interruptible node is taken back
    seed: int = 7

    # Where the simulated clock starts in a new database: 2025-03-03T00:00:00Z,
    # the Monday of the trace week.
    start_time: int = 1_740_960_000
