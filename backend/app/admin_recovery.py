"""Reset an active administrator's password from an authorized operator console."""

import asyncio
import getpass
import sys
from uuid import UUID

from app.core.security import PasswordService, utc_now
from app.db.session import engine, session_factory
from app.models.enums import RoleCode
from app.repositories.users import UserRepository
from app.services.session_revocation import revoke_account_access


async def replace_admin_password(user_id: UUID, password: str) -> None:
    if not 8 <= len(password) <= 128:
        raise ValueError("Password must contain 8–128 characters.")
    passwords = PasswordService()
    async with session_factory() as session, session.begin():
        admin = await UserRepository(session).get_by_id(user_id, for_update=True)
        if admin is None or admin.role != RoleCode.ADMIN or not admin.is_active:
            raise ValueError("Expected an active ADMIN account.")
        if passwords.verify(admin.password_hash, password):
            raise ValueError("The replacement password must differ from the current password.")
        admin.password_hash = passwords.hash(password)
        await revoke_account_access(session, admin, utc_now())


async def run_recovery(user_id: UUID, password: str) -> None:
    try:
        await replace_admin_password(user_id, password)
    finally:
        await engine.dispose()


def main() -> None:
    try:
        if not sys.stdin.isatty():
            raise ValueError("Use an interactive operator console.")
        user_id = UUID(input("Administrator UUID: ").strip())
        password = getpass.getpass("New administrator password: ")
        if password != getpass.getpass("Repeat password: "):
            raise ValueError("Passwords do not match.")
        asyncio.run(run_recovery(user_id, password))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("Administrator password replaced. Existing sessions revoked. MFA remains configured.")


if __name__ == "__main__":
    main()
