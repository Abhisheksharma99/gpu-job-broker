"""The simulated clock."""

from __future__ import annotations

import sqlite3


class SimClock:
    """Simulated time in whole seconds since the Unix epoch (UTC).

    The value is stored in the database, not in memory, so it resumes where it stopped
    after a restart and rolls back together with the transaction that moved it.
    """

    def __init__(self, conn: sqlite3.Connection, start_time: int) -> None:
        self._conn = conn
        conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('now', ?)", (start_time,))

    def now(self) -> int:
        return self._conn.execute("SELECT value FROM meta WHERE key = 'now'").fetchone()[0]

    def set(self, t: int) -> None:
        if t < self.now():
            raise ValueError("the simulated clock cannot go backwards")
        self._conn.execute("UPDATE meta SET value = ? WHERE key = 'now'", (t,))
