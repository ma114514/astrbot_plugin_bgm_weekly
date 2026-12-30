"""Weekly publication boundary, independent of the server's local timezone."""

# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import datetime as dt

from .models import BEIJING, week_range


def publication_week(now: dt.datetime) -> dt.date:
    """Monday 00:00–00:59 still belongs to the previous publication cycle."""
    local = now.astimezone(BEIJING)
    monday, _ = week_range(local)
    boundary = dt.datetime.combine(monday, dt.time(1), BEIJING)
    return monday if local >= boundary else monday - dt.timedelta(days=7)


def next_update(now: dt.datetime) -> dt.datetime:
    start = publication_week(now) + dt.timedelta(days=7)
    return dt.datetime.combine(start, dt.time(1), BEIJING)
