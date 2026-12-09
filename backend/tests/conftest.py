from __future__ import annotations

from dataclasses import replace

import pytest

from broker.config import MINUTE, Settings

# A provider with no surprises: every launch takes exactly five minutes and always works.
# Tests that are about failures switch the relevant knob back on.
CALM = Settings(boot_seconds=(5 * MINUTE, 5 * MINUTE), dud_rate=0.0, outage_rate=0.0)


@pytest.fixture
def calm() -> Settings:
    return replace(CALM)
