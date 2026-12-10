"""Shared test setup.

The published map list is the live set: this month's and last month's pins
(tools/map_archive.live_months, from map_archive.build_today()). Tests that
build the site and count pins on the map would otherwise depend on the day
the suite runs, and start failing as checked pins age out of the window.

Every test therefore builds "on" FIXED_BUILD_DAY, a day whose window holds
all the checked pins in docs/signals (1 Oct - 25 Nov 2026). Tests that want
another day still set map_archive.build_today themselves, which overrides
this.
Nothing here changes what a real publish puts on the map.
"""
from __future__ import annotations

from datetime import date

import pytest

FIXED_BUILD_DAY = date(2026, 11, 27)


@pytest.fixture(autouse=True, scope="session")
def _fixed_build_day():
    # Session scope, so module- and session-scoped build fixtures see it too.
    from tools import map_archive

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(map_archive, "build_today", lambda: FIXED_BUILD_DAY)
        yield FIXED_BUILD_DAY
