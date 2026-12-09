"""The Job Broker: accepts jobs, keeps the fleet matched to demand, records what happened.

Every command ends with reconcile(), so when submit, cancel or complete returns, anything
that could start has started and anything that should be launched has been asked for.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection

from .clock import SimClock
from .config import JOB_SIZES, NODE_TYPES, PRIORITIES, Settings
from .models import CANCELLED, FAILED, QUEUED, RUNNING, SUCCEEDED, Job, Node
from .provider import CapacityUnavailable, FakeProvider
from .scheduler import Capacity, plan

log = logging.getLogger(__name__)

_NODE_TYPES = {t.name: t for t in NODE_TYPES}

_SELECT_NODES = """
    SELECT n.*, COALESCE(
        (SELECT SUM(j.gpus) FROM jobs j WHERE j.node_id = n.id AND j.status = 'running'), 0
    ) AS used_gpus
    FROM nodes n
"""


class InvalidJob(ValueError):
    """The submission asks for something the broker cannot run."""


class JobNotFound(LookupError):
    pass


class IdempotencyConflict(Exception):
    """A client key was reused for a different job."""


class InvalidTransition(Exception):
    """The job is not in a state from which the requested change is allowed."""


class Broker:
    def __init__(
        self, conn: sqlite3.Connection, clock: SimClock, provider: FakeProvider, settings: Settings
    ) -> None:
        self._conn = conn
        self._clock = clock
        self._provider = provider
        self._settings = settings

    # Commands ---------------------------------------------------------------

    def submit(
        self,
        team: str,
        gpus: int,
        estimated_seconds: int,
        priority: str = "normal",
        client_key: str | None = None,
    ) -> tuple[Job, bool]:
        """Queue a job. Returns (job, created); created is False if client_key was seen before."""
        if not team:
            raise InvalidJob("team is required")
        if gpus not in JOB_SIZES:
            raise InvalidJob(f"gpus must be one of {JOB_SIZES}, got {gpus}")
        if estimated_seconds <= 0:
            raise InvalidJob("the estimated duration must be positive")
        if priority not in PRIORITIES:
            raise InvalidJob(f"priority must be one of {PRIORITIES}, got {priority!r}")

        if client_key is not None:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE team = ? AND client_key = ?", (team, client_key)
            ).fetchone()
            if row is not None:
                job = Job(**row)
                if (job.gpus, job.estimated_seconds, job.priority) != (gpus, estimated_seconds, priority):
                    raise IdempotencyConflict(
                        f"key {client_key!r} was already used for job {job.id} with different values"
                    )
                return job, False

        cursor = self._conn.execute(
            "INSERT INTO jobs (team, gpus, estimated_seconds, priority, status, client_key, submitted_at)"
            " VALUES (?, ?, ?, ?, 'queued', ?, ?)",
            (team, gpus, estimated_seconds, priority, client_key, self._clock.now()),
        )
        self.reconcile()
        return self.get_job(cursor.lastrowid), True

    def cancel(self, job_id: int) -> Job:
        """Cancel a queued or running job. Cancelling an already cancelled job changes nothing."""
        job = self.get_job(job_id)
        if job.status == CANCELLED:
            return job
        return self._finish(job, CANCELLED, allowed_from=(QUEUED, RUNNING))

    def complete(self, job_id: int, outcome: str) -> Job:
        """Record that a running job ended by itself, as "succeeded" or "failed"."""
        if outcome not in (SUCCEEDED, FAILED):
            raise ValueError(f"outcome must be succeeded or failed, got {outcome!r}")
        return self._finish(self.get_job(job_id), outcome, allowed_from=(RUNNING,))

    def _finish(self, job: Job, status: str, allowed_from: tuple[str, ...]) -> Job:
        if job.status not in allowed_from:
            raise InvalidTransition(f"job {job.id} is {job.status}; it cannot become {status}")
        now = self._clock.now()
        self._conn.execute("UPDATE jobs SET status = ?, finished_at = ? WHERE id = ?", (status, now, job.id))
        self._conn.execute(
            "UPDATE runs SET ended_at = ? WHERE job_id = ? AND ended_at IS NULL", (now, job.id)
        )
        if job.node_id is not None:
            self._conn.execute(
                "UPDATE nodes SET idle_since = ? WHERE id = ? AND NOT EXISTS"
                " (SELECT 1 FROM jobs WHERE node_id = nodes.id AND status = 'running')",
                (now, job.node_id),
            )
        self.reconcile()
        return self.get_job(job.id)

    # Queries ----------------------------------------------------------------

    def get_job(self, job_id: int) -> Job:
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise JobNotFound(f"no job with id {job_id}")
        return Job(**row)

    def list_jobs(
        self,
        statuses: Collection[str] = (),
        team: str | None = None,
        newest_first: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[Job], int]:
        """One page of jobs in submission order, plus how many match in total."""
        conditions, args = [], []
        if statuses:
            conditions.append(f"status IN ({', '.join('?' * len(statuses))})")
            args += statuses
        if team:
            conditions.append("team = ?")
            args.append(team)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        direction = "DESC" if newest_first else "ASC"

        total = self._conn.execute(f"SELECT COUNT(*) FROM jobs {where}", args).fetchone()[0]
        rows = self._conn.execute(
            f"SELECT * FROM jobs {where} ORDER BY submitted_at {direction}, id {direction} LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return [Job(**row) for row in rows], total

    def list_nodes(self, include_terminated: bool = False) -> list[Node]:
        where = "" if include_terminated else "WHERE n.status != 'terminated'"
        rows = self._conn.execute(f"{_SELECT_NODES} {where} ORDER BY n.launched_at, n.id")
        return [Node(**row) for row in rows]

    def stats(self) -> dict:
        """The few numbers worth watching: queue depth, the longest current wait, provider trouble."""
        now = self._clock.now()
        counts = dict(self._conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
        waiting = self._conn.execute("SELECT MIN(submitted_at) FROM jobs WHERE status = 'queued'")
        oldest = waiting.fetchone()[0]
        backoff = self._conn.execute(
            "SELECT node_type, interruptible, retry_at FROM launch_backoff WHERE retry_at > ?"
            " ORDER BY node_type, interruptible",
            (now,),
        ).fetchall()
        statuses = (QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED)
        return {
            "jobs": {status: counts.get(status, 0) for status in statuses},
            "longest_wait_seconds": 0 if oldest is None else now - oldest,
            "launch_backoff": {
                row["node_type"] + " (interruptible)" * row["interruptible"]: row["retry_at"]
                for row in backoff
            },
        }

    # Control loop -----------------------------------------------------------

    def reconcile(self) -> None:
        """Bring the fleet and the queue into line with each other. Safe to call at any time."""
        now = self._clock.now()
        self._absorb_provider_events(now)
        self._give_up_on_stuck_launches(now)
        self._schedule(now)
        self._reap_idle_nodes(now)

    def adopt_provider_state(self) -> None:
        """Compare our live nodes with the provider's and settle any difference. Run at start-up.

        With the fake provider the two cannot disagree, because a launch and our record of
        it are written in one transaction. With a real provider they can: a crash between
        the two leaves a node that bills us and that we do not know about, and a node can
        disappear while we are down.
        """
        now = self._clock.now()
        theirs = self._provider.alive()
        ours = {node.id for node in self.list_nodes()}
        for node_id in sorted(theirs - ours):
            self._provider.terminate_node(node_id)
            log.warning("terminated node %s, which the provider had and we did not know", node_id)
        for node_id in sorted(ours - theirs):
            self._lose_node(node_id, now, "lost")
        if theirs != ours:
            self.reconcile()

    def next_deadline(self) -> int | None:
        """The next moment reconcile() has something to do even if nothing else happens."""
        return self._conn.execute(
            """
            SELECT MIN(at) FROM (
                SELECT MAX(idle_since + :idle_timeout, launched_at + :min_billing) AS at
                  FROM nodes WHERE status = 'ready' AND idle_since IS NOT NULL
                UNION ALL
                SELECT launched_at + :launch_timeout FROM nodes WHERE status = 'launching'
                UNION ALL
                SELECT retry_at FROM launch_backoff WHERE retry_at > :now
            )
            """,
            self._timing(self._clock.now()),
        ).fetchone()[0]

    def _timing(self, now: int) -> dict[str, int]:
        return {
            "now": now,
            "idle_timeout": self._settings.idle_timeout,
            "min_billing": self._settings.min_billing,
            "launch_timeout": self._settings.launch_timeout,
        }

    def _absorb_provider_events(self, now: int) -> None:
        for node_id, event in self._provider.poll():
            if event == "ready":
                self._conn.execute(
                    "UPDATE nodes SET status = 'ready', ready_at = ?, idle_since = ? WHERE id = ?",
                    (now, now, node_id),
                )
                log.info("node %s is ready", node_id)
            elif event == "failed":
                self._record_end(node_id, now, "launch_failed")
            elif event == "notice":
                # Two minutes is too short to save anything that is running (nothing is
                # checkpointed), but it is enough to stop sending new work there.
                self._conn.execute("UPDATE nodes SET draining = 1 WHERE id = ?", (node_id,))
                log.info("node %s will be taken back", node_id)
            else:
                self._lose_node(node_id, now, "reclaimed")

    def _give_up_on_stuck_launches(self, now: int) -> None:
        """A node that is not ready well after the longest normal boot will never be.

        Giving it back at this point costs nothing extra (the minimum charge is already
        owed) and lets the next pass launch a replacement sooner.
        """
        stuck = self._conn.execute(
            "SELECT id FROM nodes WHERE status = 'launching' AND launched_at + :launch_timeout <= :now",
            self._timing(now),
        ).fetchall()
        for row in stuck:
            self._terminate(row["id"], now, "launch_timeout")

    def _schedule(self, now: int) -> None:
        # Apply the plan until the provider refuses a launch, then plan again with that type
        # marked unavailable. Each refusal rules out one more type, so this ends quickly.
        while True:
            decisions = plan(
                self._unfinished(), self._fleet(), self._settings, self._types_backing_off(now), now
            )
            for node_id in decisions.retire:
                self._terminate(node_id, now, "handed_over")
            for job_id, node_id in decisions.starts:
                self._start(job_id, node_id, now)
            if all(self._launch(*launch, now) for launch in decisions.launches):
                return

    def _unfinished(self) -> list[Job]:
        rows = self._conn.execute("SELECT * FROM jobs WHERE status IN ('queued', 'running')")
        return [Job(**row) for row in rows]

    def _fleet(self) -> list[Capacity]:
        return [
            Capacity(
                node.id,
                node.team,
                node.gpus,
                0 if node.draining else node.gpus - node.used_gpus,
                node.status == "ready",
                bool(node.interruptible),
            )
            for node in self.list_nodes()
        ]

    def _start(self, job_id: int, node_id: str, now: int) -> None:
        # The team comparison repeats the isolation rule at the point of writing, so a
        # planner bug cannot put two teams on one node.
        started = self._conn.execute(
            "UPDATE jobs SET status = 'running', node_id = :node, started_at = :now"
            " WHERE id = :job AND status = 'queued'"
            " AND team = (SELECT team FROM nodes WHERE id = :node AND status = 'ready')",
            {"job": job_id, "node": node_id, "now": now},
        ).rowcount
        if started != 1:
            raise RuntimeError(f"refusing to start job {job_id} on node {node_id}")
        self._conn.execute("UPDATE nodes SET idle_since = NULL WHERE id = ?", (node_id,))
        self._conn.execute(
            "INSERT INTO runs (job_id, node_id, started_at) VALUES (?, ?, ?)", (job_id, node_id, now)
        )
        log.info("job %s started on %s", job_id, node_id)

    def _launch(self, team: str, type_name: str, interruptible: bool, now: int) -> bool:
        node_type = _NODE_TYPES[type_name]
        try:
            node_id = self._provider.launch_node(type_name, interruptible)
        except CapacityUnavailable:
            self._back_off(type_name, interruptible, now)
            return False
        self._conn.execute(
            "DELETE FROM launch_backoff WHERE node_type = ? AND interruptible = ?", (type_name, interruptible)
        )
        price = node_type.price_per_hour * (self._settings.interruptible_price if interruptible else 1)
        self._conn.execute(
            "INSERT INTO nodes (id, type, team, gpus, price_per_hour, interruptible, status, launched_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'launching', ?)",
            (node_id, type_name, team, node_type.gpus, price, interruptible, now),
        )
        log.info("launched %s (%s%s) for team %s", node_id, type_name, " interruptible" * interruptible, team)
        return True

    def _back_off(self, type_name: str, interruptible: bool, now: int) -> None:
        """Wait longer after each refusal in a row: 1, 2, 4, 8, then 15 minutes."""
        row = self._conn.execute(
            "SELECT failures FROM launch_backoff WHERE node_type = ? AND interruptible = ?",
            (type_name, interruptible),
        ).fetchone()
        failures = (row["failures"] if row else 0) + 1
        delay = min(self._settings.backoff_base * 2 ** (failures - 1), self._settings.backoff_max)
        self._conn.execute(
            "INSERT OR REPLACE INTO launch_backoff (node_type, interruptible, failures, retry_at)"
            " VALUES (?, ?, ?, ?)",
            (type_name, interruptible, failures, now + delay),
        )
        log.info("provider has no %s capacity; next attempt in %d s", type_name, delay)

    def _types_backing_off(self, now: int) -> set[tuple[str, bool]]:
        rows = self._conn.execute(
            "SELECT node_type, interruptible FROM launch_backoff WHERE retry_at > ?", (now,)
        )
        return {(row["node_type"], bool(row["interruptible"])) for row in rows}

    def _reap_idle_nodes(self, now: int) -> None:
        """Give back nodes that have had no running job for idle_timeout.

        A node is never reaped inside its minimum billing period: that time is paid for
        whether we keep the node or not, so keeping it is a free chance to reuse it.
        """
        idle = self._conn.execute(
            "SELECT id FROM nodes WHERE status = 'ready' AND idle_since IS NOT NULL"
            " AND idle_since + :idle_timeout <= :now AND launched_at + :min_billing <= :now",
            self._timing(now),
        ).fetchall()
        for row in idle:
            self._terminate(row["id"], now, "idle")

    def _terminate(self, node_id: str, now: int, reason: str) -> None:
        self._provider.terminate_node(node_id)
        self._record_end(node_id, now, reason)

    def _lose_node(self, node_id: str, now: int, reason: str) -> None:
        """A node has gone while jobs were running on it. They go back to the queue.

        A job keeps its original submission time, so it is at the front of its team's queue
        again, and it restarts from the beginning: nothing is checkpointed.
        """
        self._conn.execute(
            "UPDATE runs SET ended_at = ? WHERE node_id = ? AND ended_at IS NULL", (now, node_id)
        )
        requeued = self._conn.execute(
            "UPDATE jobs SET status = 'queued', node_id = NULL, started_at = NULL,"
            " interruptions = interruptions + 1 WHERE node_id = ? AND status = 'running'",
            (node_id,),
        ).rowcount
        self._record_end(node_id, now, reason)
        log.info("%d job(s) from %s went back to the queue", requeued, node_id)

    def _record_end(self, node_id: str, now: int, reason: str) -> None:
        self._conn.execute(
            "UPDATE nodes SET status = 'terminated', terminated_at = ?, idle_since = NULL, end_reason = ?"
            " WHERE id = ?",
            (now, reason, node_id),
        )
        log.info("node %s ended (%s)", node_id, reason)
