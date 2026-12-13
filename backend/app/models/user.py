from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Integer,
    String,
    UniqueConstraint,
    event,
    inspect,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.db.base import Base
from app.models.enums import RoleCode
from app.models.mixins import TimestampMixin

if TYPE_CHECKING:
    from app.models.profile import Profile
    from app.models.refresh_session import RefreshSession
    from app.models.role_profiles import StudentProfile, TeacherProfile


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("email = lower(btrim(email))", name="ck_users_email_normalized"),
        UniqueConstraint("email", name="uq_users_email"),
    )

    id: Mapped[UUID] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[RoleCode] = mapped_column(
        Enum(RoleCode, name="user_role", native_enum=True), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    auth_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    profile: Mapped["Profile | None"] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        single_parent=True,
        uselist=False,
    )
    teacher_profile: Mapped["TeacherProfile | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )
    student_profile: Mapped["StudentProfile | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )
    refresh_sessions: Mapped[list["RefreshSession"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


@event.listens_for(Session, "before_flush")
def invalidate_changed_identity(
    session: Session, _flush_context: object, _instances: object
) -> None:
    """Serialize administrative identity edits with auth flows before touching child rows."""
    from app.core.security import utc_now
    from app.services.session_revocation import revocation_statements

    users = sorted((obj for obj in session.dirty if isinstance(obj, User)), key=lambda obj: obj.id)
    for candidate in users:
        attrs = inspect(candidate).attrs
        email_changed = attrs.email.history.has_changes()
        privilege_changed = (
            attrs.role.history.has_changes() or attrs.is_active.history.has_changes()
        )
        if not (email_changed or privilege_changed):
            continue
        # Select a column, not the ORM instance, so pending edits survive the lock.
        current_version = session.execute(
            select(User.auth_version).where(User.id == candidate.id).with_for_update()
        ).scalar_one()
        now = utc_now()
        if email_changed:
            candidate.email = candidate.email.strip().lower()
            candidate.email_verified_at = None
        candidate.auth_version = max(candidate.auth_version, current_version) + 1
        for statement in revocation_statements(candidate.id, now):
            session.execute(statement)
