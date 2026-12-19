from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from app.core.timezones import validate_timezone
from app.schemas.homework_statistics import HomeworkStatisticsDTO
from app.schemas.lessons import LessonHistoryAggregatesDTO, LessonHistoryRequest


class ReviewStatisticsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    graded_homework: int
    average_grade: float | None


class TeacherProgressRequest(LessonHistoryRequest):
    comparison_timezone: Annotated[
        str, StringConstraints(max_length=64), AfterValidator(validate_timezone)
    ] | None = None


class ProgressResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: UUID
    date_from: datetime
    date_to: datetime
    attendance: LessonHistoryAggregatesDTO
    homework: HomeworkStatisticsDTO
    reviews: ReviewStatisticsDTO


class ProgressPeriodDTO(BaseModel):
    date_from: datetime
    date_to: datetime


class MetricComparisonDTO(BaseModel):
    current: float | None
    previous: float | None
    delta: float | None
    unit: Literal["percentage_points", "assignments", "grade_points"]
    state: Literal["no_current", "no_baseline", "unchanged", "changed"]


class ProgressComparisonDTO(BaseModel):
    timezone: str
    state: Literal["comparable", "not_calendar_days"]
    current_period: ProgressPeriodDTO
    previous_period: ProgressPeriodDTO | None
    attendance_rate: MetricComparisonDTO
    submitted: MetricComparisonDTO
    completion_rate: MetricComparisonDTO
    average_grade: MetricComparisonDTO


class TeacherProgressResponse(ProgressResponse):
    comparison: ProgressComparisonDTO | None = None
