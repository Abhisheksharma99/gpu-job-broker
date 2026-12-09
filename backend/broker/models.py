"""Records the broker hands out. Field names match the table columns."""

from __future__ import annotations

from dataclasses import dataclass

# Job statuses
QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"

# Node statuses
LAUNCHING = "launching"
READY = "ready"
TERMINATED = "terminated"


@dataclass(frozen=True)
class Job:
    id: int
    team: str
    gpus: int
    estimated_seconds: int
    priority: str
    status: str
    client_key: str | None
    node_id: str | None
    submitted_at: int
    started_at: int | None  # of the current or last attempt
    finished_at: int | None
    interruptions: int = 0  # times a node was taken from under it


@dataclass(frozen=True)
class Node:
    id: str
    type: str
    team: str
    gpus: int
    price_per_hour: float
    interruptible: int
    status: str
    draining: int  # the provider has given notice; no new jobs go here
    launched_at: int
    ready_at: int | None
    idle_since: int | None
    terminated_at: int | None
    end_reason: str | None
    used_gpus: int  # GPUs held by running jobs; computed, not stored
