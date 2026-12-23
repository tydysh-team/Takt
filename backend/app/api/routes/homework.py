from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import (
    get_current_active_user,
    get_current_student,
    get_current_teacher,
)
from app.core.config import Settings, get_settings
from app.db.session import get_db_session
from app.models.homework import HomeworkStatus
from app.models.user import User
from app.schemas.homework import (
    HomeworkCreate,
    HomeworkDTO,
    HomeworkPage,
    HomeworkReviewCreate,
    HomeworkRevisionCreate,
    HomeworkSubmissionDTO,
    HomeworkSubmissionResult,
    PendingSubmissionDTO,
    PendingSubmissionPage,
)
from app.services.homework import HomeworkFailure, HomeworkService
from app.storage.s3 import S3Storage

router = APIRouter(tags=["Homework"])


def validate_period(date_from: datetime | None, date_to: datetime | None) -> None:
    if date_from is not None and date_to is not None and date_from >= date_to:
        raise HTTPException(422, "date_from must be earlier than date_to")


def attachment_response(
    stream: AsyncIterator[bytes], name: str, mime: str, size: int
) -> StreamingResponse:
    filename = quote(name, safe="")
    return StreamingResponse(
        stream,
        media_type=mime,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Content-Length": str(size),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def get_homework_storage(settings: Annotated[Settings, Depends(get_settings)]) -> S3Storage | None:
    return S3Storage(settings) if settings.s3_access_key and settings.s3_secret_key else None


def get_homework_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> HomeworkService:
    return HomeworkService(session)


@router.post("/homework", response_model=HomeworkDTO, status_code=201)
async def create_homework(
    teacher: Annotated[User, Depends(get_current_teacher)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    storage: Annotated[S3Storage | None, Depends(get_homework_storage)],
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
    settings: Annotated[Settings, Depends(get_settings)],
    student_id: Annotated[UUID, Form()],
    title: Annotated[str, Form()],
    due_at: Annotated[datetime, Form()],
    description: Annotated[str | None, Form()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
) -> HomeworkDTO:
    try:
        payload = HomeworkCreate(
            student_id=student_id, title=title, description=description, due_at=due_at
        )
    except ValidationError as exc:
        from fastapi.exceptions import RequestValidationError

        raise RequestValidationError(exc.errors()) from exc
    return await HomeworkService(session, storage, settings=settings).create(
        teacher, payload, files or [], idempotency_key
    )


@router.get("/homework", response_model=HomeworkPage)
async def teacher_homework(
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
    student_id: UUID | None = None,
    limit: int = 20,
    offset: int = 0,
    search: str | None = Query(default=None, max_length=200),
    status: HomeworkStatus | None = None,
    date_from: AwareDatetime | None = None,
    date_to: AwareDatetime | None = None,
) -> HomeworkPage:
    if not 1 <= limit <= 100 or offset < 0:
        from fastapi import HTTPException

        raise HTTPException(422, "Invalid pagination")
    validate_period(date_from, date_to)
    return await service.list_page(
        teacher, student_id, limit, offset, search=search, status=status,
        date_from=date_from, date_to=date_to,
    )


@router.get("/homework/{homework_id}", response_model=HomeworkDTO)
async def teacher_homework_detail(
    homework_id: UUID,
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
) -> HomeworkDTO:
    return await service.get(teacher, homework_id)


@router.get("/students/me/homework", response_model=HomeworkPage)
async def student_homework(
    student: Annotated[User, Depends(get_current_student)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
    teacher_id: UUID | None = None,
    limit: int = 20,
    offset: int = 0,
    search: str | None = Query(default=None, max_length=200),
    status: HomeworkStatus | None = None,
    date_from: AwareDatetime | None = None,
    date_to: AwareDatetime | None = None,
) -> HomeworkPage:
    if not 1 <= limit <= 100 or offset < 0:
        from fastapi import HTTPException

        raise HTTPException(422, "Invalid pagination")
    validate_period(date_from, date_to)
    return await service.list_page(
        student, teacher_id, limit, offset, search=search, status=status,
        date_from=date_from, date_to=date_to,
    )


@router.get("/students/me/homework/{homework_id}", response_model=HomeworkDTO)
async def student_homework_detail(
    homework_id: UUID,
    student: Annotated[User, Depends(get_current_student)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
) -> HomeworkDTO:
    return await service.get(student, homework_id)


@router.get("/homework/{homework_id}/attachments/{attachment_id}/download")
async def download_homework_attachment(
    homework_id: UUID,
    attachment_id: UUID,
    user: Annotated[User, Depends(get_current_active_user)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
    storage: Annotated[S3Storage | None, Depends(get_homework_storage)],
) -> StreamingResponse:
    attachment = await service.attachment(user, homework_id, attachment_id)
    if storage is None:
        raise HomeworkFailure("storage_unavailable", "Хранилище файлов недоступно.", 503)
    try:
        stream = await storage.download_object(attachment.storage_key)
    except HomeworkFailure:
        raise
    except Exception as exc:
        raise HomeworkFailure("storage_unavailable", "Хранилище файлов недоступно.", 503) from exc
    return attachment_response(
        stream, attachment.original_name, attachment.mime_type, attachment.size_bytes
    )


@router.post(
    "/homework/{homework_id}/submissions", response_model=HomeworkSubmissionResult, status_code=201
)
async def submit_homework(
    homework_id: UUID,
    student: Annotated[User, Depends(get_current_student)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    storage: Annotated[S3Storage | None, Depends(get_homework_storage)],
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
    settings: Annotated[Settings, Depends(get_settings)],
    comment: Annotated[str | None, Form()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
) -> HomeworkSubmissionResult:
    return await HomeworkService(session, storage, settings=settings).submit(
        student, homework_id, comment, files or [], idempotency_key
    )


@router.get("/teachers/me/homework/submissions/pending", response_model=PendingSubmissionPage)
async def pending_submissions(
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
    limit: int = 20,
    offset: int = 0,
    student_id: UUID | None = None,
) -> PendingSubmissionPage:
    if not 1 <= limit <= 100 or offset < 0:
        from fastapi import HTTPException

        raise HTTPException(422, "Invalid pagination")
    return await service.pending(teacher, limit, offset, student_id)


@router.get(
    "/teachers/me/homework/submissions/{submission_id}", response_model=PendingSubmissionDTO
)
async def teacher_submission_detail(
    submission_id: UUID,
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
) -> PendingSubmissionDTO:
    return await service.teacher_submission(teacher, submission_id)


@router.post(
    "/teachers/me/homework/submissions/{submission_id}/review",
    response_model=HomeworkSubmissionDTO,
)
async def accept_submission(
    submission_id: UUID,
    payload: HomeworkReviewCreate,
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
) -> HomeworkSubmissionDTO:
    return await service.review_submission(teacher, submission_id, accepted=payload)


@router.post(
    "/teachers/me/homework/submissions/{submission_id}/revision",
    response_model=HomeworkSubmissionDTO,
)
async def request_revision(
    submission_id: UUID,
    payload: HomeworkRevisionCreate,
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
) -> HomeworkSubmissionDTO:
    return await service.review_submission(teacher, submission_id, revision=payload)


@router.get(
    "/teachers/me/homework/{homework_id}/submissions", response_model=list[HomeworkSubmissionDTO]
)
async def teacher_submission_history(
    homework_id: UUID,
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
) -> list[HomeworkSubmissionDTO]:
    return await service.history(teacher, homework_id)


@router.get(
    "/students/me/homework/{homework_id}/submissions", response_model=list[HomeworkSubmissionDTO]
)
async def student_submission_history(
    homework_id: UUID,
    student: Annotated[User, Depends(get_current_student)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
) -> list[HomeworkSubmissionDTO]:
    return await service.history(student, homework_id)


@router.get(
    "/students/me/homework/{homework_id}/submissions/{submission_id}/attachments/{attachment_id}/download"
)
async def download_student_submission_attachment(
    homework_id: UUID,
    submission_id: UUID,
    attachment_id: UUID,
    student: Annotated[User, Depends(get_current_student)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
    storage: Annotated[S3Storage | None, Depends(get_homework_storage)],
) -> StreamingResponse:
    attachment = await service.student_submission_attachment(
        student, homework_id, submission_id, attachment_id
    )
    if storage is None:
        raise HomeworkFailure("storage_unavailable", "Хранилище файлов недоступно.", 503)
    try:
        stream = await storage.download_object(attachment.storage_key)
    except Exception as exc:
        raise HomeworkFailure("storage_unavailable", "Хранилище файлов недоступно.", 503) from exc
    return attachment_response(
        stream, attachment.original_name, attachment.mime_type, attachment.size_bytes
    )


@router.get(
    "/teachers/me/homework/submissions/{submission_id}/attachments/{attachment_id}/download"
)
async def download_submission_attachment(
    submission_id: UUID,
    attachment_id: UUID,
    teacher: Annotated[User, Depends(get_current_teacher)],
    service: Annotated[HomeworkService, Depends(get_homework_service)],
    storage: Annotated[S3Storage | None, Depends(get_homework_storage)],
) -> StreamingResponse:
    attachment = await service.submission_attachment(teacher, submission_id, attachment_id)
    if storage is None:
        raise HomeworkFailure("storage_unavailable", "Хранилище файлов недоступно.", 503)
    try:
        stream = await storage.download_object(attachment.storage_key)
    except Exception as exc:
        raise HomeworkFailure("storage_unavailable", "Хранилище файлов недоступно.", 503) from exc
    return attachment_response(
        stream, attachment.original_name, attachment.mime_type, attachment.size_bytes
    )
