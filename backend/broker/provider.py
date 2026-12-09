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

    def launch_node(self, node_type: str, interruptible: bool = False) -> str:
        """Ask for a node. Billing starts now; it becomes ready (or fails) later.

        An interruptible node costs a fraction of the price and can be taken back.
        """
        now = self._clock.now()
        if self._in_outage(node_type, interruptible, now):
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
        price = self._prices[node_type]
        reclaim_at = None
        if interruptible:
            price *= self._settings.interruptible_price
            # A constant chance per hour of being taken back: an exponential lifetime.
            reclaim_at = now + int(rng.expovariate(self._settings.reclaim_rate) * HOUR)
        node_id = f"node-{sequence:04d}"
        self._conn.execute(
            "INSERT INTO provider_nodes (id, type, price_per_hour, state, launched_at, ready_at, fails_at,"
            " reclaim_at) VALUES (?, ?, ?, 'launching', ?, ?, ?, ?)",
            (
                node_id,
                node_type,
                price,
                now,
                None if is_dud else now + boot,
                now + self._settings.dud_reported_after if is_dud else None,
                reclaim_at,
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
        """What has happened to our nodes since the last poll, oldest first.

        Each item is (node_id, event). The events are "ready" and "failed" for a launch, and
        "notice" then "reclaimed" for an interruptible node that is being taken back.
        """
        now = self._clock.now()
        events = []

        resolved = self._conn.execute(
            "SELECT id, ready_at IS NOT NULL AS booted FROM provider_nodes"
            " WHERE state = 'launching' AND COALESCE(ready_at, fails_at) <= ?"
            " ORDER BY COALESCE(ready_at, fails_at), id",
            (now,),
        ).fetchall()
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

        going = self._conn.execute(
            "SELECT id, reclaim_at, notified FROM provider_nodes"
            " WHERE state IN ('launching', 'ready') AND reclaim_at - ? <= ? ORDER BY reclaim_at, id",
            (self._settings.reclaim_notice, now),
        ).fetchall()
        for row in going:
            if not row["notified"]:
                self._conn.execute("UPDATE provider_nodes SET notified = 1 WHERE id = ?", (row["id"],))
                events.append((row["id"], "notice"))
            if row["reclaim_at"] <= now:
                self._conn.execute(
                    "UPDATE provider_nodes SET state = 'reclaimed', ended_at = reclaim_at WHERE id = ?",
                    (row["id"],),
                )
                events.append((row["id"], "reclaimed"))
        return events

    def next_event_at(self) -> int | None:
        """When poll() will next have something to report. Only the simulation loop may look."""
        return self._conn.execute(
            """
            SELECT MIN(at) FROM (
                SELECT COALESCE(ready_at, fails_at) AS at FROM provider_nodes WHERE state = 'launching'
                UNION ALL
                SELECT CASE WHEN notified THEN reclaim_at ELSE reclaim_at - :notice END
                  FROM provider_nodes WHERE state IN ('launching', 'ready') AND reclaim_at IS NOT NULL
            )
            """,
            {"notice": self._settings.reclaim_notice},
        ).fetchone()[0]

    def alive(self) -> set[str]:
        """Ids of the nodes the provider considers ours and running."""
        rows = self._conn.execute("SELECT id FROM provider_nodes WHERE state IN ('launching', 'ready')")
        return {row["id"] for row in rows}

    def invoice(self) -> float:
        """Everything owed so far: per second from launch, with the minimum charge per node."""
        return self._conn.execute(
            "SELECT COALESCE(SUM(price_per_hour"
            "  * MAX(COALESCE(ended_at, :now) - launched_at, :min_billing)), 0) / 3600.0"
            " FROM provider_nodes",
            {"now": self._clock.now(), "min_billing": self._settings.min_billing},
        ).fetchone()[0]

    def _in_outage(self, node_type: str, interruptible: bool, now: int) -> bool:
        """Capacity outages are windows of time, so failed launches arrive in bursts.

        Each (market, hour) independently contains an outage with probability outage_rate,
        where a market is a node type, normal or interruptible.
        """
        market = f"{node_type}/interruptible" if interruptible else node_type
        hour = now // HOUR
        rng = self._rng("outage", market, hour)
        if rng.random() >= self._settings.outage_rate:
            return False
        shortest, longest = self._settings.outage_seconds
        start = hour * HOUR + rng.randrange(HOUR - longest)
        return start <= now < start + rng.randint(shortest, longest)

    def _rng(self, *what: object) -> random.Random:
        return random.Random(f"{self._settings.seed}/" + "/".join(map(str, what)))
