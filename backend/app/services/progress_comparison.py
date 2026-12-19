"""Calculate US-20 period boundaries and deltas from existing aggregates."""

from datetime import UTC, date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from app.schemas.lessons import LessonHistoryRequest
from app.schemas.progress import (
    MetricComparisonDTO,
    ProgressComparisonDTO,
    ProgressPeriodDTO,
    ProgressResponse,
)


def previous_calendar_period(
    period: LessonHistoryRequest, zone: ZoneInfo
) -> LessonHistoryRequest | None:
    def day_start(day: date) -> datetime:
        return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)

    try:
        start = period.date_from.astimezone(zone).date()
        end = period.date_to.astimezone(zone).date()
        if start >= end or (
            period.date_from != day_start(start) or period.date_to != day_start(end)
        ):
            return None
        previous_start = day_start(start - (end - start))
        if previous_start >= day_start(start):
            return None
    except (OverflowError, ValueError):
        return None
    return LessonHistoryRequest(date_from=previous_start, date_to=day_start(start))


def _metric(
    current: float | None,
    previous: float | None,
    unit: Literal["percentage_points", "assignments", "grade_points"],
) -> MetricComparisonDTO:
    if current is None:
        return MetricComparisonDTO(
            current=None, previous=previous, delta=None, unit=unit, state="no_current"
        )
    if previous is None:
        return MetricComparisonDTO(
            current=current, previous=None, delta=None, unit=unit, state="no_baseline"
        )
    delta = round(current - previous, 2)
    return MetricComparisonDTO(
        current=current,
        previous=previous,
        delta=delta,
        unit=unit,
        state="unchanged" if delta == 0 else "changed",
    )


def compare_progress(
    current: ProgressResponse, previous: ProgressResponse | None, timezone: str
) -> ProgressComparisonDTO:
    return ProgressComparisonDTO(
        timezone=timezone,
        state="comparable" if previous is not None else "not_calendar_days",
        current_period=ProgressPeriodDTO(date_from=current.date_from, date_to=current.date_to),
        previous_period=(
            ProgressPeriodDTO(date_from=previous.date_from, date_to=previous.date_to)
            if previous is not None
            else None
        ),
        attendance_rate=_metric(
            current.attendance.attendance_rate,
            previous.attendance.attendance_rate if previous else None,
            "percentage_points",
        ),
        submitted=_metric(
            current.homework.submitted if current.homework.assigned else None,
            previous.homework.submitted if previous and previous.homework.assigned else None,
            "assignments",
        ),
        completion_rate=_metric(
            current.homework.completion_rate,
            previous.homework.completion_rate if previous else None,
            "percentage_points",
        ),
        average_grade=_metric(
            current.reviews.average_grade,
            previous.reviews.average_grade if previous else None,
            "grade_points",
        ),
    )
