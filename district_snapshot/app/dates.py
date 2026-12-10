"""Shared date handling — IST-correct calendar dates + consistent year inference.

Two classes of bug this centralizes (they used to be re-implemented, and disagree,
per adapter):

  * IST vs UTC. Every source labels its nights in India local time (IST). A
    timestamp that arrives as an epoch or a UTC ISO string ("...Z") must be read
    in IST *before* taking the calendar date — otherwise an after-midnight club
    night (e.g. 01:30 IST = 20:00 UTC the previous day) lands a day early and
    mismatches District, which already normalizes to IST. Naive datetimes (no tz)
    are assumed already-local and taken as-is.

  * Year inference. Sources that print "05 Aug" with no year must roll to next
    year based on the whole DATE being past, not just the month. Rolling on the
    month alone stamps an event earlier-this-month-but-past-day with the current
    year, so it reads as past and gets dropped — silently losing a real next-year
    event at the month boundary.

All adapters should build dates through here so the two rules hold identically
everywhere and the matcher's date logic can trust them.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

# District timestamps (and everyone else's) are Indian local time.
IST = timezone(timedelta(hours=5, minutes=30))

# name -> month number, both full ("august") and 3-letter ("aug") forms.
MONTHS: dict[str, int] = {}
for _i, _name in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], start=1):
    MONTHS[_name.lower()] = _i
    MONTHS[_name[:3].lower()] = _i


def ist_today() -> date:
    """Today's date in IST — the reference for 'is this past?' and year rolls."""
    return datetime.now(IST).date()


def epoch_to_ist_date(epoch, unit: str = "s") -> date | None:
    """Unix epoch (seconds by default, or 'ms') -> IST calendar date."""
    try:
        v = float(epoch)
    except (TypeError, ValueError):
        return None
    if unit == "ms":
        v /= 1000.0
    try:
        return datetime.fromtimestamp(v, tz=IST).date()
    except (ValueError, OSError, OverflowError):
        return None


def to_ist_date(value) -> date | None:
    """A datetime / date / ISO-ish string -> IST calendar date.

    Timezone-aware inputs are converted to IST first. Naive datetimes and bare
    date strings are assumed already-local and taken verbatim (no shift)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        return value
    else:
        s = str(value).strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            try:
                return date.fromisoformat(s[:10])
            except ValueError:
                return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(IST)
    return dt.date()


def build_upcoming_date(month: int, day: int, year: int | None = None,
                        today: date | None = None) -> date | None:
    """Assemble a date. With an explicit `year`, use it. Without one, pick the
    year that keeps the date upcoming — roll to next year only once the whole
    (month, day) is in the past relative to `today` (day-level, not month-level)."""
    if year is not None:
        try:
            return date(year, month, day)
        except ValueError:
            return None
    today = today or ist_today()
    for y in (today.year, today.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            return None  # invalid day/month (e.g. Feb 30) — no year will fix it
        if d >= today:
            return d
    return None
