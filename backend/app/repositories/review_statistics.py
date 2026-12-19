from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

from sqlalchemy import case, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.homework import Homework, HomeworkReview, HomeworkSubmission, ReviewDecision
from app.repositories.homework_statistics import (
    HomeworkStatisticsCounts,
    HomeworkStatisticsRepository,
)


@dataclass(frozen=True, slots=True)
class ReviewStatisticsCounts:
    graded_homework: int
    average_grade: float | None


class ReviewStatisticsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def with_homework_for_student(
        self, teacher_id: UUID | None, student_id: UUID, date_from: datetime, date_to: datetime
    ) -> tuple[HomeworkStatisticsCounts, ReviewStatisticsCounts]:
        # The latest attempt determines the final result. An unreviewed attempt or
        # needs_revision decision has no applicable numeric grade.
        final_grade = (
            select(case((HomeworkReview.decision == ReviewDecision.ACCEPTED, HomeworkReview.grade)))
            .select_from(HomeworkSubmission)
            .outerjoin(HomeworkReview, HomeworkReview.submission_id == HomeworkSubmission.id)
            .where(HomeworkSubmission.homework_id == Homework.id)
            .order_by(HomeworkSubmission.attempt_no.desc())
            .limit(1)
            .correlate(Homework)
            .scalar_subquery()
        )
        cohort = select(final_grade.label("grade")).where(
            Homework.student_id == student_id,
            Homework.created_at >= date_from,
            Homework.created_at < date_to,
        )
        if teacher_id is not None:
            cohort = cohort.where(Homework.teacher_id == teacher_id)
        grades = cohort.subquery()
        reviews = select(
            func.count(grades.c.grade).label("graded_homework"),
            func.avg(grades.c.grade).label("average_grade"),
        ).subquery()
        homework = HomeworkStatisticsRepository.counts_subquery(
            teacher_id, student_id, date_from, date_to
        )
        # One statement gives both result sets the same PostgreSQL snapshot
        # while a submission or review is being committed.
        row = (await self._session.execute(
            select(homework, reviews).select_from(homework.join(reviews, true()))
        )).one()
        average = cast(Decimal | None, row.average_grade)
        return HomeworkStatisticsCounts.from_row(row._mapping), ReviewStatisticsCounts(
            graded_homework=cast(int, row.graded_homework),
            average_grade=round(float(average), 2) if average is not None else None,
        )
