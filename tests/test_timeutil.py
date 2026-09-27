from datetime import UTC, date, datetime

import pytest

from assistant.timeutil import (
    format_local,
    local_midnight,
    parse_date,
    parse_local_datetime,
    period_range,
    to_iso,
    to_local_iso,
)
from tests.fakes import IST


def test_datetime_without_offset_is_local_time():
    assert parse_local_datetime("2026-09-27T18:00", IST) == datetime(
        2026, 9, 27, 12, 30, tzinfo=UTC
    )


def test_explicit_offset_is_respected():
    assert parse_local_datetime("2026-09-27T18:00+00:00", IST) == datetime(
        2026, 9, 27, 18, 0, tzinfo=UTC
    )


def test_invalid_datetime_is_rejected():
    with pytest.raises(ValueError, match="ISO-8601"):
        parse_local_datetime("tomorrow at six", IST)


def test_parse_date():
    assert parse_date("2026-09-28") == date(2026, 9, 28)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_date("28/09/2026")


def test_stored_format_is_utc():
    local = datetime(2026, 9, 27, 18, 0, tzinfo=IST)
    assert to_iso(local) == "2026-09-27T12:30:00+00:00"


def test_to_local_iso():
    assert to_local_iso("2026-09-27T12:30:00+00:00", IST) == "2026-09-27T18:00+05:30"
    assert to_local_iso(None, IST) is None


def test_format_local():
    assert format_local(datetime(2026, 9, 27, 12, 30, tzinfo=UTC), IST) == "Sun 27 Sep 2026, 18:00"


@pytest.mark.parametrize(
    ("anchor", "period", "expected"),
    [
        (date(2026, 9, 30), "day", (date(2026, 9, 30), date(2026, 9, 30))),
        (date(2026, 9, 30), "week", (date(2026, 9, 28), date(2026, 10, 4))),
        (date(2026, 9, 28), "week", (date(2026, 9, 28), date(2026, 10, 4))),
        (date(2026, 10, 4), "week", (date(2026, 9, 28), date(2026, 10, 4))),
        (date(2026, 12, 31), "month", (date(2026, 12, 1), date(2026, 12, 31))),
        (date(2028, 2, 1), "month", (date(2028, 2, 1), date(2028, 2, 29))),
    ],
)
def test_period_range(anchor, period, expected):
    assert period_range(anchor, period) == expected


def test_unknown_period():
    with pytest.raises(ValueError, match="day, week or month"):
        period_range(date(2026, 9, 30), "year")


def test_local_midnight():
    assert to_iso(local_midnight(date(2026, 9, 28), IST)) == "2026-09-27T18:30:00+00:00"
