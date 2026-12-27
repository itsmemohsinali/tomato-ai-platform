from datetime import UTC, date, datetime

import pytest

from tomato_mcp.periods import InvalidPeriodError, Period, PeriodName, resolve_period

# 11:30 on 15 March 2026 in India.
NOON = datetime(2026, 3, 15, 6, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("name", "first", "last"),
    [
        ("today", date(2026, 3, 15), date(2026, 3, 15)),
        ("yesterday", date(2026, 3, 14), date(2026, 3, 14)),
        ("last_7_days", date(2026, 3, 9), date(2026, 3, 15)),
        ("last_30_days", date(2026, 2, 14), date(2026, 3, 15)),
        ("this_month", date(2026, 3, 1), date(2026, 3, 15)),
    ],
)
def test_named_periods_count_whole_indian_days(name: PeriodName, first: date, last: date) -> None:
    assert resolve_period(name, None, None, NOON) == Period(first, last)


def test_the_indian_day_changes_at_18_30_utc() -> None:
    before = datetime(2026, 3, 31, 18, 29, 59, tzinfo=UTC)
    after = datetime(2026, 3, 31, 18, 30, tzinfo=UTC)

    assert resolve_period("today", None, None, before).last_day == date(2026, 3, 31)
    assert resolve_period("today", None, None, after).last_day == date(2026, 4, 1)
    assert resolve_period("this_month", None, None, after).first_day == date(2026, 4, 1)


def test_a_day_runs_from_18_30_utc_to_18_30_utc() -> None:
    period = Period(date(2026, 3, 14), date(2026, 3, 14))

    assert period.starts_at == datetime(2026, 3, 13, 18, 30, tzinfo=UTC)
    assert period.ends_at == datetime(2026, 3, 14, 18, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2026, 3, 1), date(2026, 3, 5), Period(date(2026, 3, 1), date(2026, 3, 5))),
        (date(2026, 3, 10), None, Period(date(2026, 3, 10), date(2026, 3, 15))),
        (None, date(2026, 3, 5), Period(date(2026, 3, 5), date(2026, 3, 5))),
    ],
)
def test_dates_replace_the_name(start: date | None, end: date | None, expected: Period) -> None:
    assert resolve_period("today", start, end, NOON) == expected


def test_a_range_covers_at_most_400_days() -> None:
    end = date(2026, 3, 15)

    assert resolve_period("today", date(2025, 2, 9), end, NOON).last_day == end
    with pytest.raises(InvalidPeriodError, match="at most 400 days"):
        resolve_period("today", date(2025, 2, 8), end, NOON)


def test_a_range_cannot_end_before_it_starts() -> None:
    with pytest.raises(InvalidPeriodError, match="after the end date"):
        resolve_period("today", date(2026, 3, 5), date(2026, 3, 1), NOON)
