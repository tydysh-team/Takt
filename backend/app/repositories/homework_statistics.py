from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Subquery

from app.models.homework import Homework, HomeworkReview, HomeworkSubmission, ReviewDecision


@dataclass(frozen=True, slots=True)
class HomeworkStatisticsCounts:
    assigned: int
    submitted: int
    reviewed: int
    late: int
    revision_required: int

    @classmethod
    def from_row(cls, row: RowMapping) -> "HomeworkStatisticsCounts":
        return cls(
            assigned=int(row["assigned"]),
            submitted=int(row["submitted"]),
            reviewed=int(row["reviewed"]),
            late=int(row["late"]),
            revision_required=int(row["revision_required"]),
        )


class HomeworkStatisticsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def count_for_student(
        self, teacher_id: UUID | None, student_id: UUID, date_from: datetime, date_to: datetime
    ) -> HomeworkStatisticsCounts:
        counts = self.counts_subquery(teacher_id, student_id, date_from, date_to)
        statement = select(counts)
        row = (await self._session.execute(statement)).one()
        return HomeworkStatisticsCounts.from_row(row._mapping)

    @staticmethod
    def counts_subquery(
        teacher_id: UUID | None, student_id: UUID, date_from: datetime, date_to: datetime
    ) -> Subquery:
        # Each EXISTS is correlated to one Homework, so retries and review history cannot
        # multiply a count. Submission/review timestamps are intentionally unrestricted.
        submitted = (
            select(HomeworkSubmission.id)
            .where(HomeworkSubmission.homework_id == Homework.id)
            .exists()
        )
        accepted = (
            select(HomeworkReview.id)
            .join(HomeworkSubmission, HomeworkSubmission.id == HomeworkReview.submission_id)
            .where(
                HomeworkSubmission.homework_id == Homework.id,
                HomeworkReview.decision == ReviewDecision.ACCEPTED,
            )
            .exists()
        )
        late = (
            select(HomeworkSubmission.id)
            .where(
                HomeworkSubmission.homework_id == Homework.id,
                HomeworkSubmission.is_late.is_(True),
                HomeworkSubmission.submitted_at > Homework.due_at,
            )
            .exists()
        )
        revision_required = (
            select(HomeworkReview.id)
            .join(HomeworkSubmission, HomeworkSubmission.id == HomeworkReview.submission_id)
            .where(
                HomeworkSubmission.homework_id == Homework.id,
                HomeworkReview.decision == ReviewDecision.NEEDS_REVISION,
            )
            .exists()
        )
        conditions = (
            Homework.student_id == student_id,
            Homework.created_at >= date_from,
            Homework.created_at < date_to,
        )
        statement = select(
            func.count(Homework.id).label("assigned"),
            func.count(case((submitted, 1))).label("submitted"),
            func.count(case((accepted, 1))).label("reviewed"),
            func.count(case((late, 1))).label("late"),
            func.count(case((revision_required, 1))).label("revision_required"),
        ).where(*conditions)
        if teacher_id is not None:
            statement = statement.where(Homework.teacher_id == teacher_id)
        return statement.subquery()
