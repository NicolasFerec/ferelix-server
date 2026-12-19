"""Last-resort local recovery for operators who already control the database."""

import asyncio
import sys
from getpass import getpass

from sqlalchemy import select

from app.database import async_session_maker
from app.models import User
from app.services.accounts import change_password


async def reset(username: str, password: str) -> None:
    async with async_session_maker() as session:
        admin = await session.scalar(
            select(User).where(User.username_normalized == username.strip().casefold(), User.is_admin, User.is_active)
        )
        if admin is None:
            raise SystemExit("Active administrator not found")
        await change_password(session, admin, password)
        await session.commit()


def main() -> None:
    if not sys.stdin.isatty():
        raise SystemExit("Run interactively on the server")
    username = input("Administrator username: ")
    password = getpass("New password: ")
    if not 12 <= len(password) <= 1024 or password != getpass("Repeat password: "):
        raise SystemExit("Provide matching passwords of 12 to 1024 characters")
    asyncio.run(reset(username, password))
    print("Administrator password changed. Sign in again on each device.")


if __name__ == "__main__":
    main()
