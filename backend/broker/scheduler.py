"""Scheduling decisions as pure functions: given the queue and the fleet, say what to do next.

Nothing here touches the database, the clock or the provider, and nothing is remembered
between calls. The broker calls plan() after every change and applies the result, so a
decision that could not be carried out (a launch the provider refused, say) is simply
made again on the next pass.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Collection
from dataclasses import dataclass, replace

from .config import NODE_TYPES, PRIORITIES, NodeType, Settings
from .models import Job

_RANK = {priority: rank for rank, priority in enumerate(PRIORITIES)}


@dataclass
class Capacity:
    """A node as the planner sees it. `free` shrinks as the pass hands its GPUs out."""

    node_id: str | None  # None for a node this pass has decided to launch
    team: str
    gpus: int
    free: int
    ready: bool


@dataclass(frozen=True)
class Plan:
    starts: list[tuple[int, str]]  # (job id, node id): start the job there now
    launches: list[tuple[str, str]]  # (team, node type): ask the provider for a node


def plan(
    queued: list[Job],
    fleet: list[Capacity],
    settings: Settings,
    unavailable: Collection[str] = (),
) -> Plan:
    """Decide which queued jobs start where and which nodes to launch.

    `fleet` is every node that is alive. `unavailable` names node types the provider has
    recently refused. A job with no place to go is left out of the plan and stays queued.
    """
    fleet = [replace(node) for node in fleet]
    queues = _team_queues(queued)
    starts: list[tuple[int, str]] = []
    launches: list[tuple[str, str]] = []

    while queues:
        team = _next_team(queues, fleet, settings.queue_order)
        job = queues[team].popleft()
        if not queues[team]:
            del queues[team]

        node = _best_fit(job, fleet)
        if node is None:
            if not _may_launch(team, fleet, settings):
                continue
            waiting = job.gpus + sum(later.gpus for later in queues.get(team, ()))
            node_type = _node_type(job, waiting, fleet, unavailable)
            if node_type is None:
                continue
            node = Capacity(None, team, node_type.gpus, node_type.gpus, ready=False)
            fleet.append(node)
            launches.append((team, node_type.name))
        node.free -= job.gpus  # on a node that is still booting this is a reservation
        if node.ready:
            starts.append((job.id, node.node_id))

    return Plan(starts, launches)


def _team_queues(queued: list[Job]) -> dict[str, deque[Job]]:
    """Each team's jobs in that team's own order: priority first, then age."""
    queues: dict[str, deque[Job]] = {}
    for job in sorted(queued, key=lambda j: (_RANK[j.priority], j.submitted_at, j.id)):
        queues.setdefault(job.team, deque()).append(job)
    return queues


def _next_team(queues: dict[str, deque[Job]], fleet: list[Capacity], queue_order: str) -> str:
    """Whose turn it is. This only matters when teams compete for the right to launch."""

    def oldest_first(team: str) -> tuple[int, int]:
        head = queues[team][0]
        return head.submitted_at, head.id

    if queue_order == "fifo":
        return min(queues, key=lambda team: (_RANK[queues[team][0].priority], *oldest_first(team)))

    held = Counter()
    for node in fleet:
        held[node.team] += node.gpus
    return min(queues, key=lambda team: (held[team], *oldest_first(team)))


def _best_fit(job: Job, fleet: list[Capacity]) -> Capacity | None:
    """The fullest node of the job's own team that still has room.

    The team check is the isolation rule: two teams never share a node. A ready node is
    preferred to one that is still booting, so the job starts as early as it can.
    """
    candidates = [node for node in fleet if node.team == job.team and node.free >= job.gpus]
    return min(candidates, key=lambda node: (not node.ready, node.free), default=None)


def _may_launch(team: str, fleet: list[Capacity], settings: Settings) -> bool:
    if len(fleet) >= settings.max_nodes:
        return False
    return sum(node.team == team for node in fleet) < settings.max_nodes_per_team


def _node_type(
    job: Job, waiting: int, fleet: list[Capacity], unavailable: Collection[str]
) -> NodeType | None:
    """The node type to launch for this job, or None if the provider cannot supply it now."""
    smallest_fit = next(t for t in NODE_TYPES if t.gpus >= job.gpus)
    return None if smallest_fit.name in unavailable else smallest_fit
