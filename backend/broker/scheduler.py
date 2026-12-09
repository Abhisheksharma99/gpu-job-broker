"""Scheduling decisions as pure functions: given the jobs and the fleet, say what to do next.

Nothing here touches the database, the clock or the provider, and nothing is remembered
between calls. The broker calls plan() after every change and applies the result, so a
decision that could not be carried out (a launch the provider refused, say) is simply
made again on the next pass.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace

from .config import NODE_TYPES, PRIORITIES, NodeType, Settings
from .models import QUEUED, Job

_RANK = {priority: rank for rank, priority in enumerate(PRIORITIES)}


@dataclass
class Capacity:
    """A node as the planner sees it. `free` shrinks as the pass hands its GPUs out."""

    node_id: str | None  # None for a node this pass has decided to launch
    team: str
    gpus: int
    free: int
    ready: bool
    interruptible: bool = False


@dataclass(frozen=True)
class Plan:
    retire: list[str]  # node ids with nothing running: give them back first to free their slots
    starts: list[tuple[int, str]]  # (job id, node id): start the job there now
    launches: list[tuple[str, str, bool]]  # (team, node type, interruptible): ask for a node


def plan(
    jobs: list[Job],
    fleet: list[Capacity],
    settings: Settings,
    unavailable: Collection[tuple[str, bool]] = (),
    now: int = 0,
) -> Plan:
    """Decide which queued jobs start where and which nodes to launch.

    `jobs` is every unfinished job, queued or running. `fleet` is every node that is alive.
    `unavailable` holds the (node type, interruptible) pairs the provider has recently
    refused. `now` is only used to see how long each job has waited. A queued job with no
    place to go is left out of the plan and stays queued.
    """
    fleet = [replace(node) for node in fleet]
    queues = _team_queues((job for job in jobs if job.status == QUEUED), now, settings.priority_aging)
    retire = _free_slots_for_locked_out_teams(queues, fleet, settings)
    starts: list[tuple[int, str]] = []
    launches: list[tuple[str, str, bool]] = []

    while queues:
        team = _next_team(queues, fleet, settings.queue_order)
        job = queues[team].popleft()
        if not queues[team]:
            del queues[team]

        cheap = _may_be_interrupted(job, settings)
        node = _best_fit(job, cheap, fleet)
        if node is None:
            teammates = [other for other in jobs if other.team == team and other.id != job.id]
            launch = _what_to_launch(job, cheap, teammates, fleet, settings, unavailable)
            if launch is not None:
                node_type, interruptible = launch
                node = Capacity(None, team, node_type.gpus, node_type.gpus, False, interruptible)
                fleet.append(node)
                launches.append((team, node_type.name, interruptible))
            elif job.interruptions == 0:
                # No node can be launched. Rather than wait, a job that would normally be kept
                # off interruptible nodes takes spare room on one of its team's, if there is any.
                node = _best_fit(job, True, fleet)
            if node is None:
                continue
        node.free -= job.gpus  # on a node that is still booting this is a reservation
        if node.ready:
            starts.append((job.id, node.node_id))

    return Plan(retire, starts, launches)


def _may_be_interrupted(job: Job, settings: Settings) -> bool:
    """Whether a node launched for this job may be an interruptible one.

    A job that has already lost a node once is never exposed to that again.
    """
    return job.priority in settings.interruptible_priorities and job.interruptions == 0


def _team_queues(queued: Iterable[Job], now: int, aging: int) -> dict[str, deque[Job]]:
    """Each team's queued jobs in that team's own order: priority first, then age.

    A job moves up one priority level for every `aging` seconds it has waited, so a team's
    low-priority work cannot be starved for ever by a steady stream of its high-priority work.
    """

    def rank(job: Job) -> int:
        return max(0, _RANK[job.priority] - (now - job.submitted_at) // aging)

    queues: dict[str, deque[Job]] = {}
    for job in sorted(queued, key=lambda j: (rank(j), j.submitted_at, j.id)):
        queues.setdefault(job.team, deque()).append(job)
    return queues


def _free_slots_for_locked_out_teams(
    queues: dict[str, deque[Job]], fleet: list[Capacity], settings: Settings
) -> list[str]:
    """Make sure a team that holds no node at all is not kept out by a full fleet.

    The per-team limit keeps two slots away from any one team, but those two can be taken
    as well. When that happens, each waiting team that holds nothing is given a slot from
    whichever team holds the most nodes (and at least two). That team's emptiest node is
    given back at once if nothing is running on it. Otherwise it is closed to new jobs for
    this pass; the same choice is made again on every pass, so the node drains and is given
    back when its last job ends. Running work is never interrupted.

    Returns the ids of the nodes to give back, and removes them from `fleet`.
    """
    retire: list[str] = []
    if settings.queue_order != "fair":
        return retire

    holders = {node.team for node in fleet}
    locked_out = [team for team in queues if team not in holders]
    locked_out.sort(key=lambda team: (queues[team][0].submitted_at, queues[team][0].id))
    spare = settings.max_nodes - len(fleet)

    for _ in locked_out:
        if spare > 0:
            spare -= 1  # there is a free slot for this team already
            continue
        held = Counter(node.team for node in fleet)
        donor, count = max(held.items(), key=lambda item: (item[1], item[0]))
        if count < 2:
            break
        theirs = [node for node in fleet if node.team == donor]
        emptiest = min(theirs, key=lambda node: (node.gpus - node.free, node.ready, node.node_id))
        if emptiest.free == emptiest.gpus:
            fleet.remove(emptiest)
            retire.append(emptiest.node_id)
        else:
            emptiest.free = 0
    return retire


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


def _best_fit(job: Job, cheap: bool, fleet: list[Capacity]) -> Capacity | None:
    """The fullest node of the job's own team that still has room.

    The team check is the isolation rule: two teams never share a node. Only a job that may
    be interrupted is put on an interruptible node, but such a job is also welcome to spare
    room on the team's normal nodes, which is already paid for. A ready node is preferred
    to one that is still booting, so the job starts as early as it can.
    """
    candidates = [
        node
        for node in fleet
        if node.team == job.team and node.free >= job.gpus and (cheap or not node.interruptible)
    ]
    return min(candidates, key=lambda node: (not node.ready, node.free), default=None)


def _what_to_launch(
    job: Job,
    cheap: bool,
    teammates: list[Job],
    fleet: list[Capacity],
    settings: Settings,
    unavailable: Collection[tuple[str, bool]],
) -> tuple[NodeType, bool] | None:
    """The (node type, interruptible) to launch for a job that fits nowhere, or None.

    `teammates` are the team's other unfinished jobs.

    Size: the largest type that the team's present work would fill. For each type, take the
    room left beside this job and ask whether the teammates that are small enough to go in
    that room, and allowed on that kind of node, add up to it. A team with little going on
    therefore gets the smallest node that fits. A team with a lot of small work in flight
    gets a big node, because node slots are the scarce resource and a burst must not spend
    them on tiny nodes. If the provider is out of the preferred type we take a smaller one
    that qualifies, never a larger one: that would pay for GPUs nothing suggests we need.

    Market: interruptible if the job may be interrupted and the provider has such a node.
    Otherwise a normal node, so a provider shortage in one market does not hold the job up.
    """
    own = sum(node.team == job.team for node in fleet)
    if len(fleet) >= settings.max_nodes or own >= settings.max_nodes_per_team:
        return None

    fits = [t for t in NODE_TYPES if t.gpus >= job.gpus]
    for interruptible in (True, False) if cheap else (False,):
        companions = [
            other.gpus for other in teammates if not interruptible or _may_be_interrupted(other, settings)
        ]

        def would_fill(node_type: NodeType, companions: list[int] = companions) -> bool:
            room = node_type.gpus - job.gpus
            return sum(size for size in companions if size <= room) >= room

        preferred = [t for t in reversed(fits) if would_fill(t)] or fits[:1]
        for node_type in preferred:
            if (node_type.name, interruptible) not in unavailable:
                return node_type, interruptible
    return None
