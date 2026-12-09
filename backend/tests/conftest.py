from __future__ import annotations

from dataclasses import replace

import pytest

from broker.config import MINUTE, Settings
from broker.simulation import Simulation

# A provider with no surprises: every launch takes exactly five minutes and always works.
# Tests that are about failures switch the relevant knob back on. The policy values are
# pinned here so the tests do not move when a default is retuned.
CALM = Settings(
    boot_seconds=(5 * MINUTE, 5 * MINUTE),
    dud_rate=0.0,
    outage_rate=0.0,
    start_time=0,
    idle_timeout=10 * MINUTE,
    max_nodes_per_team=5,
    interruptible_priorities=(),
)


@pytest.fixture
def calm() -> Settings:
    return replace(CALM)


@pytest.fixture
def sim(calm) -> Simulation:
    return Simulation(":memory:", calm)
