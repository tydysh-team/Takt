from datetime import datetime
from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.refresh_session import RefreshSession
from app.models.user import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_email(self, email: str, *, for_update: bool = False) -> User | None:
        statement = (
            select(User)
            .where(User.email == email)
            .options(selectinload(User.profile))
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(statement)

    async def get_by_id(self, user_id: UUID, *, for_update: bool = False) -> User | None:
        statement = (
            select(User)
            .where(User.id == user_id)
            .options(selectinload(User.profile))
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(statement)

    async def get_by_active_session(
        self, user_id: UUID, family_id: UUID, now: datetime
    ) -> User | None:
        active = exists().where(
            RefreshSession.user_id == user_id,
            RefreshSession.family_id == family_id,
            RefreshSession.revoked_at.is_(None),
            RefreshSession.expires_at > now,
        )
        return await self._session.scalar(
            select(User).where(User.id == user_id, active).options(selectinload(User.profile))
        )

    def add(self, user: User) -> None:
        self._session.add(user)
