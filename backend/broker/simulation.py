"""The simulated world the broker runs in: a clock we control, a fake cloud, pretend jobs."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from .broker import Broker
from .clock import SimClock
from .config import Settings
from .db import connect, transaction
from .models import CANCELLED
from .provider import FakeProvider

# A running job ends when its true duration has passed. Jobs with no recorded truth
# (anything submitted over HTTP) are assumed to run for exactly their estimate.
_JOB_END = "j.started_at + COALESCE(o.actual_seconds, j.estimated_seconds)"
_RUNNING_JOBS = "jobs j LEFT JOIN sim_outcomes o ON o.job_id = j.id WHERE j.status = 'running'"


class Simulation:
    """One database file, and the broker, clock and provider that live in it.

    Time never moves on its own. advance() jumps from one due event to the next, so a week
    of simulated time takes about as long as the number of things that happen in it.
    """

    def __init__(self, db_path: str = ":memory:", settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.conn = connect(db_path)
        self.clock = SimClock(self.conn, self.settings.start_time)
        self.provider = FakeProvider(self.conn, self.clock, self.settings)
        self.broker = Broker(self.conn, self.clock, self.provider, self.settings)
        self._lock = threading.RLock()
        with self.transaction():
            self.broker.adopt_provider_state()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run one command: one caller at a time, and all of its writes or none of them."""
        with self._lock, transaction(self.conn):
            yield

    def close(self) -> None:
        self.conn.close()

    def advance(self, seconds: int) -> None:
        self.advance_to(self.clock.now() + seconds)

    def advance_to(self, target: int) -> None:
        """Move the clock to `target`, stopping at every moment in between when something is due."""
        while (due := self._next_event_at()) is not None and due <= target:
            now = max(due, self.clock.now())
            self.clock.set(now)
            self._end_due_jobs()
            self.broker.reconcile()
            if (again := self._next_event_at()) is not None and again <= now:
                raise RuntimeError(f"simulation is stuck: an event due at {again} was not handled")
        self.clock.set(target)

    def run_until_quiet(self) -> None:
        """Advance until nothing more will happen: every job has ended and every node is given back."""
        while (due := self._next_event_at()) is not None:
            self.advance_to(due)

    def set_outcome(self, job_id: int, actual_seconds: int, outcome: str) -> None:
        """Tell the simulated world how long a job will really run and how it will end.

        Only the simulation reads this. The scheduler sees the estimate and nothing else.
        """
        self.conn.execute(
            "INSERT INTO sim_outcomes (job_id, actual_seconds, outcome) VALUES (?, ?, ?)",
            (job_id, actual_seconds, outcome),
        )

    def _next_event_at(self) -> int | None:
        job_end = self.conn.execute(f"SELECT MIN({_JOB_END}) FROM {_RUNNING_JOBS}").fetchone()[0]
        times = (job_end, self.provider.next_event_at(), self.broker.next_deadline())
        return min((t for t in times if t is not None), default=None)

    def _end_due_jobs(self) -> None:
        due = self.conn.execute(
            f"SELECT j.id, COALESCE(o.outcome, 'succeeded') AS outcome FROM {_RUNNING_JOBS}"
            f" AND {_JOB_END} <= ? ORDER BY {_JOB_END}, j.id",
            (self.clock.now(),),
        ).fetchall()
        for row in due:
            if row["outcome"] == CANCELLED:
                self.broker.cancel(row["id"])
            else:
                self.broker.complete(row["id"], row["outcome"])
