"""Named periods and date ranges as Indian calendar days, the days budgets are counted in."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Literal

# IST has no daylight saving, so a fixed offset is exact.
IST = timezone(timedelta(hours=5, minutes=30), "IST")
# The trace store keeps 400 days.
MAX_DAYS = 400

PeriodName = Literal["today", "yesterday", "last_7_days", "last_30_days", "this_month"]


class InvalidPeriodError(ValueError):
    """The dates cannot be used; the message is written for the person asking."""


@dataclass(frozen=True, slots=True)
class Period:
    first_day: date
    last_day: date

    @property
    def starts_at(self) -> datetime:
        return _midnight(self.first_day)

    @property
    def ends_at(self) -> datetime:
        """The first moment after the period."""
        return _midnight(self.last_day + timedelta(days=1))


def resolve_period(name: PeriodName, start: date | None, end: date | None, now: datetime) -> Period:
    """`start` and `end` (both included) win over the name; one alone means up to today, or that
    single day."""
    today = now.astimezone(IST).date()
    if start is None and end is None:
        return _named(name, today)
    first = start or end or today
    last = end or today
    if first > last:
        raise InvalidPeriodError("The start date is after the end date.")
    if (last - first).days >= MAX_DAYS:
        raise InvalidPeriodError(f"A period can cover at most {MAX_DAYS} days.")
    return Period(first, last)


def _named(name: PeriodName, today: date) -> Period:
    match name:
        case "today":
            return Period(today, today)
        case "yesterday":
            yesterday = today - timedelta(days=1)
            return Period(yesterday, yesterday)
        case "last_7_days":
            return Period(today - timedelta(days=6), today)
        case "last_30_days":
            return Period(today - timedelta(days=29), today)
        case "this_month":
            return Period(today.replace(day=1), today)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), IST).astimezone(UTC)
