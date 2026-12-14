from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AttendanceNotAvailableError,
    ConnectionNotFoundError,
    ForbiddenError,
    LessonNotCancellableError,
    LessonNotFoundError,
    LessonNotReschedulableError,
    LessonParticipantInvalidError,
    LessonScheduleUnchangedError,
    LessonSeriesTimeInvalidError,
    LessonStartInPastError,
    LessonTimeConflictError,
    StudentNotAvailableError,
    StudentScheduleConflictError,
)
from app.core.security import utc_now
from app.models.enums import AttendanceValue, LessonStatus, RoleCode
from app.models.lesson import Lesson, LessonParticipant
from app.models.user import User
from app.repositories.lessons import (
    LessonAccessScope,
    LessonConflictRecord,
    LessonRecord,
    LessonRepository,
)
from app.repositories.teacher_student_relations import TeacherStudentRelationRepository
from app.repositories.users import UserRepository
from app.schemas.connections import StudentRefDTO
from app.schemas.lessons import (
    LessonAttendanceUpdateRequest,
    LessonCancelRequest,
    LessonConflictDTO,
    LessonCreate,
    LessonHistoryRequest,
    LessonHistoryResponse,
    LessonRescheduleRequest,
    LessonSearchRequest,
    LessonSeriesCreate,
    PersonScheduleRequest,
)
from app.services.lesson_series import (
    LessonSeriesTimeError,
    SeriesInterval,
    SeriesOverlap,
    build_series_intervals,
    find_series_overlaps,
    generate_weekly_starts,
)
from app.services.lesson_views import (
    calculate_lesson_history_aggregates,
    calculate_lesson_status,
    lesson_ends_at,
    lesson_to_history_item,
)


class LessonService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._lessons = LessonRepository(session)
        self._relations = TeacherStudentRelationRepository(session)
        self._users = UserRepository(session)

    async def create(self, teacher: User, payload: LessonCreate) -> Lesson:
        try:
            await self._lock_teacher(teacher)
            await self._lock_participants(teacher.id, payload.participant_ids)
            now = utc_now()
            if payload.starts_at < now:
                raise LessonStartInPastError()

            await self._check_students(
                payload.participant_ids, teacher.id, payload.starts_at, payload.duration_minutes
            )

            conflicts = await self._lessons.find_conflicts(
                teacher.id,
                payload.starts_at,
                payload.duration_minutes,
            )
            if conflicts and not payload.confirm_conflict:
                raise self._conflict_error(conflicts)

            lesson = Lesson(
                teacher_id=teacher.id,
                participants=[LessonParticipant(student_id=sid) for sid in payload.participant_ids],
                title=payload.title,
                description=payload.description,
                starts_at=payload.starts_at,
                duration_minutes=payload.duration_minutes,
            )
            self._lessons.add(lesson)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return lesson

    async def create_series(self, teacher: User, payload: LessonSeriesCreate) -> list[Lesson]:
        try:
            locked_teacher = await self._lock_teacher(teacher)
            await self._lock_participants(teacher.id, payload.participant_ids)

            timezone_name = (
                locked_teacher.profile.timezone if locked_teacher.profile is not None else None
            )
            if timezone_name is None:
                raise LessonSeriesTimeInvalidError(
                    message="В профиле преподавателя не указана timezone."
                )
            try:
                starts = generate_weekly_starts(
                    payload.starts_at,
                    timezone_name,
                    payload.count,
                )
                intervals = build_series_intervals(starts, payload.duration_minutes)
            except LessonSeriesTimeError as exc:
                raise LessonSeriesTimeInvalidError(message=str(exc)) from exc

            now = utc_now()
            if any(interval.starts_at < now for interval in intervals):
                raise LessonStartInPastError()

            existing_conflicts: list[tuple[SeriesInterval, LessonConflictRecord]] = []
            student_conflicts: list[dict[str, Any]] = []
            for interval in intervals:
                student_conflicts.extend(
                    await self._student_conflicts(
                        payload.participant_ids,
                        teacher.id,
                        interval.starts_at,
                        payload.duration_minutes,
                        series_number=interval.index + 1,
                    )
                )
                conflicts = await self._lessons.find_conflicts(
                    teacher.id,
                    interval.starts_at,
                    payload.duration_minutes,
                )
                existing_conflicts.extend((interval, conflict) for conflict in conflicts)
            if student_conflicts:
                raise StudentScheduleConflictError(context={"conflicts": student_conflicts})
            series_conflicts = find_series_overlaps(intervals)
            if (existing_conflicts or series_conflicts) and not payload.confirm_conflict:
                raise self._series_conflict_error(existing_conflicts, series_conflicts)

            lessons = [
                Lesson(
                    teacher_id=teacher.id,
                    participants=[
                        LessonParticipant(student_id=sid) for sid in payload.participant_ids
                    ],
                    title=payload.title,
                    description=payload.description,
                    starts_at=interval.starts_at,
                    duration_minutes=payload.duration_minutes,
                )
                for interval in intervals
            ]
            self._session.add_all(lessons)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return lessons

    async def reschedule(
        self,
        teacher: User,
        lesson_id: UUID,
        payload: LessonRescheduleRequest,
    ) -> LessonRecord:
        try:
            await self._lock_teacher(teacher)
            student_ids = await self._lessons.get_teacher_lesson_student_ids(teacher.id, lesson_id)
            if not student_ids:
                raise LessonNotFoundError()
            for student_id in sorted(student_ids):
                await self._lessons.lock_student_schedule(student_id)
            record = await self._lessons.get_teacher_lesson_for_update(teacher.id, lesson_id)
            if record is None:
                raise LessonNotFoundError()

            lesson = record.lesson
            now = utc_now()
            if calculate_lesson_status(lesson, now) != LessonStatus.PLANNED:
                raise LessonNotReschedulableError()
            if payload.starts_at < now:
                raise LessonStartInPastError()
            if payload.starts_at == lesson.starts_at:
                raise LessonScheduleUnchangedError()

            await self._check_students(
                student_ids,
                teacher.id,
                payload.starts_at,
                lesson.duration_minutes,
                exclude_lesson_id=lesson.id,
            )

            conflicts = await self._lessons.find_conflicts(
                teacher.id,
                payload.starts_at,
                lesson.duration_minutes,
                exclude_lesson_id=lesson.id,
            )
            if conflicts and not payload.confirm_conflict:
                raise self._conflict_error(conflicts)

            lesson.starts_at = payload.starts_at
            lesson.rescheduled_at = now
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return record

    async def cancel(
        self,
        teacher: User,
        lesson_id: UUID,
        payload: LessonCancelRequest | None = None,
    ) -> LessonRecord:
        try:
            await self._lock_teacher(teacher)
            student_ids = await self._lessons.get_teacher_lesson_student_ids(teacher.id, lesson_id)
            if not student_ids:
                raise LessonNotFoundError()
            for student_id in sorted(student_ids):
                await self._lessons.lock_student_schedule(student_id)
            record = await self._lessons.get_teacher_lesson_for_update(teacher.id, lesson_id)
            if record is None:
                raise LessonNotFoundError()

            lesson = record.lesson
            now = utc_now()
            if lesson.cancelled_at is not None:
                await self._session.commit()
                return record
            if calculate_lesson_status(lesson, now) not in (
                LessonStatus.PLANNED,
                LessonStatus.IN_PROGRESS,
            ):
                raise LessonNotCancellableError()

            lesson.cancelled_at = now
            lesson.cancellation_reason = payload.reason if payload is not None else None
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return record

    async def update_attendance(
        self,
        teacher: User,
        lesson_id: UUID,
        payload: LessonAttendanceUpdateRequest,
    ) -> LessonRecord:
        try:
            await self._lock_teacher(teacher)
            record = await self._lessons.get_teacher_lesson_for_update(teacher.id, lesson_id)
            if record is None:
                raise LessonNotFoundError()

            lesson = record.lesson
            now = utc_now()
            if calculate_lesson_status(lesson, now) not in (
                LessonStatus.IN_PROGRESS,
                LessonStatus.COMPLETED,
            ):
                raise AttendanceNotAvailableError()

            participant = next(
                (p for p in lesson.participants if p.student_id == payload.student_id), None
            )
            if payload.student_id is None and len(lesson.participants) == 1:
                participant = lesson.participants[0]
            if participant is None:
                raise LessonParticipantInvalidError()
            value = {
                "present": AttendanceValue.PRESENT,
                "absent": AttendanceValue.ABSENT,
                "not_set": None,
            }[payload.attendance]
            if participant.attendance != value:
                participant.attendance = value
                participant.attendance_updated_at = now if value is not None else None
            if value is None:
                participant.attendance_updated_at = None
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return record

    async def _lock_teacher(self, teacher: User) -> User:
        locked_teacher = await self._users.get_by_id(teacher.id, for_update=True)
        if (
            locked_teacher is None
            or locked_teacher.role != RoleCode.TEACHER
            or not locked_teacher.is_active
        ):
            raise ForbiddenError()
        return locked_teacher

    @staticmethod
    def _conflict_error(conflicts: list[LessonConflictRecord]) -> LessonTimeConflictError:
        items = [
            LessonConflictDTO(
                id=record.lesson.id,
                title=record.lesson.title,
                starts_at=record.lesson.starts_at,
                ends_at=lesson_ends_at(record.lesson),
                duration_minutes=record.lesson.duration_minutes,
                student=(
                    StudentRefDTO(
                        id=record.lesson.participants[0].student_id,
                        first_name=record.lesson.participants[0].profile.first_name,
                        last_name=record.lesson.participants[0].profile.last_name,
                        middle_name=record.lesson.participants[0].profile.middle_name,
                    )
                    if len(record.lesson.participants) == 1
                    else None
                ),
                participant_count=len(record.lesson.participants),
            ).model_dump(mode="json")
            for record in conflicts
        ]
        return LessonTimeConflictError(context={"conflicts": items})

    async def _lock_participants(self, teacher_id: UUID, student_ids: list[UUID]) -> None:
        # Roles are exclusive. Keep the existing teacher -> students -> relations order;
        # sort every student lock to serialize overlapping groups without deadlocks.
        # Reject non-students before taking locks: a malformed request must never
        # acquire another teacher row after locking its own teacher.
        eligible = set(
            (
                await self._session.scalars(
                    select(User.id).where(
                        User.id.in_(student_ids),
                        User.role == RoleCode.STUDENT,
                    )
                )
            ).all()
        )
        if eligible != set(student_ids):
            raise StudentNotAvailableError()
        for student_id in sorted(student_ids):
            await self._lessons.lock_student_schedule(student_id)
        for student_id in sorted(student_ids):
            if await self._relations.get_student(teacher_id, student_id, for_update=True) is None:
                raise StudentNotAvailableError()

    async def _student_conflicts(
        self,
        student_ids: list[UUID],
        teacher_id: UUID,
        starts_at: datetime,
        duration: int,
        *,
        exclude_lesson_id: UUID | None = None,
        series_number: int | None = None,
    ) -> list[dict[str, Any]]:
        conflicts = await self._lessons.find_participant_conflicts(
            student_ids,
            teacher_id,
            starts_at,
            duration,
            exclude_lesson_id=exclude_lesson_id,
        )
        items = [
            {
                "student_id": str(sid),
                "student_name": name,
                "starts_at": start.isoformat(),
                "ends_at": end.isoformat(),
                **({"series_number": series_number} if series_number is not None else {}),
            }
            for sid, name, start, end in conflicts
        ]
        return items

    async def _check_students(
        self,
        student_ids: list[UUID],
        teacher_id: UUID,
        starts_at: datetime,
        duration: int,
        *,
        exclude_lesson_id: UUID | None = None,
    ) -> None:
        conflicts = await self._student_conflicts(
            student_ids,
            teacher_id,
            starts_at,
            duration,
            exclude_lesson_id=exclude_lesson_id,
        )
        if conflicts:
            raise StudentScheduleConflictError(context={"conflicts": conflicts})

    @classmethod
    def _series_conflict_error(
        cls,
        existing: list[tuple[SeriesInterval, LessonConflictRecord]],
        internal: list[SeriesOverlap],
    ) -> LessonTimeConflictError:
        conflicts: list[dict[str, Any]] = []
        for interval, record in existing:
            item = cls._conflict_error([record]).context
            assert item is not None
            existing_lesson = item["conflicts"][0]
            conflicts.append(
                {
                    "type": "existing_lesson",
                    "series_index": interval.index,
                    "series_number": interval.index + 1,
                    "series_starts_at": interval.starts_at.isoformat(),
                    "series_ends_at": interval.ends_at.isoformat(),
                    "lesson": existing_lesson,
                }
            )
        conflicts.extend(
            {
                "type": "within_series",
                "series_index": overlap.first.index,
                "series_number": overlap.first.index + 1,
                "series_starts_at": overlap.first.starts_at.isoformat(),
                "series_ends_at": overlap.first.ends_at.isoformat(),
                "other_series_index": overlap.second.index,
                "other_series_number": overlap.second.index + 1,
                "other_series_starts_at": overlap.second.starts_at.isoformat(),
                "other_series_ends_at": overlap.second.ends_at.isoformat(),
            }
            for overlap in internal
        )
        return LessonTimeConflictError(context={"conflicts": conflicts})

    async def search(self, user: User, filters: LessonSearchRequest) -> list[LessonRecord]:
        return await self._lessons.search(
            self._access_scope(user),
            date_from=filters.date_from,
            date_to=filters.date_to,
        )

    async def next_planned(self, user: User, *, now: datetime) -> LessonRecord | None:
        if user.role not in (RoleCode.TEACHER, RoleCode.STUDENT):
            raise ForbiddenError()
        return await self._lessons.next_planned(self._access_scope(user), now=now)

    async def student_history(
        self,
        teacher: User,
        student_id: UUID,
        filters: LessonHistoryRequest,
        *,
        now: datetime,
    ) -> LessonHistoryResponse:
        if teacher.role != RoleCode.TEACHER or not teacher.is_active:
            raise ForbiddenError()
        if await self._relations.get_student(teacher.id, student_id) is None:
            raise ConnectionNotFoundError()

        lessons = await self._lessons.list_student_history(
            teacher.id,
            student_id,
            date_from=filters.date_from,
            date_to=filters.date_to,
        )
        history = [lesson_to_history_item(lesson, now, student_id) for lesson in lessons]
        return LessonHistoryResponse(
            student_id=student_id,
            date_from=filters.date_from,
            date_to=filters.date_to,
            history=history,
            aggregates=calculate_lesson_history_aggregates(history),
        )

    async def person_schedule(
        self,
        user: User,
        person_id: UUID,
        filters: PersonScheduleRequest,
    ) -> tuple[list[LessonRecord], list[tuple[datetime, datetime]]]:
        if user.role == RoleCode.TEACHER:
            if await self._relations.get_student(user.id, person_id) is None:
                raise ConnectionNotFoundError()
            teacher_id, student_id, selected_is_teacher = user.id, person_id, False
        elif user.role == RoleCode.STUDENT:
            if await self._relations.get_teacher(user.id, person_id) is None:
                raise ConnectionNotFoundError()
            teacher_id, student_id, selected_is_teacher = person_id, user.id, True
        else:
            raise ForbiddenError()
        return await self._lessons.person_schedule(
            teacher_id,
            student_id,
            date_from=filters.date_from,
            date_to=filters.date_to,
            now=utc_now(),
            selected_is_teacher=selected_is_teacher,
        )

    async def get_by_id(self, user: User, lesson_id: UUID) -> LessonRecord:
        record = await self._lessons.get_accessible_by_id(
            lesson_id,
            self._access_scope(user),
        )
        if record is None:
            raise LessonNotFoundError()
        return record

    @staticmethod
    def _access_scope(user: User) -> LessonAccessScope:
        if user.role == RoleCode.TEACHER:
            return LessonAccessScope(teacher_id=user.id)
        if user.role == RoleCode.STUDENT:
            return LessonAccessScope(student_id=user.id)
        if user.role == RoleCode.ADMIN:
            return LessonAccessScope()
        raise ForbiddenError()
