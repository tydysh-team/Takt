from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.schemas.lessons import LessonHistoryRequest
from app.services.progress_comparison import _metric, previous_calendar_period


@pytest.mark.parametrize(
    ("start", "end", "previous"),
    [
        ("2026-03-28T23:00Z", "2026-03-29T22:00Z", "2026-03-27T23:00Z"),
        ("2026-10-24T22:00Z", "2026-10-25T23:00Z", "2026-10-23T22:00Z"),
        ("2026-12-31T23:00Z", "2027-01-07T23:00Z", "2026-12-24T23:00Z"),
        ("2026-03-29T22:00Z", "2026-04-12T22:00Z", "2026-03-15T23:00Z"),
    ],
)
def test_previous_period_uses_local_days(start: str, end: str, previous: str) -> None:
    current = LessonHistoryRequest(
        date_from=datetime.fromisoformat(start), date_to=datetime.fromisoformat(end)
    )
    result = previous_calendar_period(current, ZoneInfo("Europe/Berlin"))
    assert result is not None
    assert result.date_from == datetime.fromisoformat(previous)
    assert result.date_to == current.date_from


@pytest.mark.parametrize(
    ("current", "previous", "state", "delta"),
    [
        (85, 75, "changed", 10),
        (70, 90, "changed", -20),
        (0, 0, "unchanged", 0),
        (5, 0, "changed", 5),
        (0, None, "no_baseline", None),
        (None, 0, "no_current", None),
    ],
)
def test_compare_metric_preserves_missing_and_zero(
    current: float | None, previous: float | None, state: str, delta: float | None
) -> None:
    result = _metric(current, previous, "percentage_points")
    assert (result.state, result.delta) == (state, delta)
