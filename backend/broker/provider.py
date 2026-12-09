"""A fake cloud provider that behaves as the brief describes.

Its nodes are stored in the database because they belong to the cloud, not to our process:
after a broker restart they are still alive and still billing.

Every random choice is a pure function of (seed, what is being decided), never of a random
stream held in memory. The same seed therefore gives the same weather on every run, and a
restart in the middle changes nothing.
"""

from __future__ import annotations

import random
import sqlite3

from .clock import SimClock
from .config import HOUR, NODE_TYPES, Settings


class CapacityUnavailable(Exception):
    """The provider has no capacity for this node type right now."""


class QuotaExceeded(Exception):
    """The account already has the maximum number of nodes alive."""


class FakeProvider:
    def __init__(self, conn: sqlite3.Connection, clock: SimClock, settings: Settings) -> None:
        self._conn = conn
        self._clock = clock
        self._settings = settings
        self._prices = {t.name: t.price_per_hour for t in NODE_TYPES}

    def launch_node(self, node_type: str) -> str:
        """Ask for a node. Billing starts now; it becomes ready (or fails) later."""
        now = self._clock.now()
        if self._in_outage(node_type, now):
            raise CapacityUnavailable(node_type)
        alive, launched = self._conn.execute(
            "SELECT COALESCE(SUM(state IN ('launching', 'ready')), 0), COUNT(*) FROM provider_nodes"
        ).fetchone()
        if alive >= self._settings.max_nodes:
            raise QuotaExceeded(f"{alive} nodes are already alive")

        sequence = launched + 1
        rng = self._rng("launch", sequence)
        is_dud = rng.random() < self._settings.dud_rate
        boot = rng.randint(*self._settings.boot_seconds)
        node_id = f"node-{sequence:04d}"
        self._conn.execute(
            "INSERT INTO provider_nodes (id, type, price_per_hour, state, launched_at, ready_at, fails_at)"
            " VALUES (?, ?, ?, 'launching', ?, ?, ?)",
            (
                node_id,
                node_type,
                self._prices[node_type],
                now,
                None if is_dud else now + boot,
                now + self._settings.dud_reported_after if is_dud else None,
            ),
        )
        return node_id

    def terminate_node(self, node_id: str) -> None:
        """Give a node back. Billing stops now, subject to the minimum."""
        self._conn.execute(
            "UPDATE provider_nodes SET state = 'terminated', ended_at = ?"
            " WHERE id = ? AND state IN ('launching', 'ready')",
            (self._clock.now(), node_id),
        )

    def poll(self) -> list[tuple[str, str]]:
        """Return (node_id, "ready" | "failed") for launches that have resolved since the last poll."""
        now = self._clock.now()
        resolved = self._conn.execute(
            "SELECT id, ready_at IS NOT NULL AS booted FROM provider_nodes"
            " WHERE state = 'launching' AND COALESCE(ready_at, fails_at) <= ?"
            " ORDER BY COALESCE(ready_at, fails_at), id",
            (now,),
        ).fetchall()
        events = []
        for row in resolved:
            if row["booted"]:
                self._conn.execute("UPDATE provider_nodes SET state = 'ready' WHERE id = ?", (row["id"],))
                events.append((row["id"], "ready"))
            else:
                self._conn.execute(
                    "UPDATE provider_nodes SET state = 'failed', ended_at = fails_at WHERE id = ?",
                    (row["id"],),
                )
                events.append((row["id"], "failed"))
        return events

    def next_event_at(self) -> int | None:
        """When the next launch resolves. Only the simulation loop may look at this."""
        return self._conn.execute(
            "SELECT MIN(COALESCE(ready_at, fails_at)) FROM provider_nodes WHERE state = 'launching'"
        ).fetchone()[0]

    def invoice(self) -> float:
        """Everything owed so far: per second from launch, with the minimum charge per node."""
        return self._conn.execute(
            "SELECT COALESCE(SUM(price_per_hour"
            "  * MAX(COALESCE(ended_at, :now) - launched_at, :min_billing)), 0) / 3600.0"
            " FROM provider_nodes",
            {"now": self._clock.now(), "min_billing": self._settings.min_billing},
        ).fetchone()[0]

    def _in_outage(self, node_type: str, now: int) -> bool:
        """Capacity outages are windows of time, so failed launches arrive in bursts.

        Each (node type, hour) independently contains an outage with probability outage_rate.
        """
        hour = now // HOUR
        rng = self._rng("outage", node_type, hour)
        if rng.random() >= self._settings.outage_rate:
            return False
        shortest, longest = self._settings.outage_seconds
        start = hour * HOUR + rng.randrange(HOUR - longest)
        return start <= now < start + rng.randint(shortest, longest)

    def _rng(self, *what: object) -> random.Random:
        return random.Random(f"{self._settings.seed}/" + "/".join(map(str, what)))
