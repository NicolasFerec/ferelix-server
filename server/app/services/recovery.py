"""Public requests only queue a notice. Credentials change through accounts.change_password."""

import asyncio
import logging
import os
import secrets
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import or_, update
from sqlalchemy.exc import SQLAlchemyError

from app import database
from app.models import User
from app.services import unraid

logger = logging.getLogger(__name__)
_recent: OrderedDict[str, tuple[float, int]] = OrderedDict()


def allow_request(address: str) -> bool:
    # Single API worker. Bound memory even when addresses rotate.
    now = time.monotonic()
    start, count = _recent.pop(address, (now, 0))
    if now - start >= 300:
        start, count = now, 0
    _recent[address] = start, count + 1
    if len(_recent) > 4096:
        _recent.popitem(last=False)
    return count < 10


async def request_recovery(username: str) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        async with database.async_session_maker() as session:
            # One pending notice per user. Ignoring one retains the cooldown.
            created = await session.scalar(
                update(User)
                .where(
                    User.username_normalized == username.strip().casefold(),
                    User.is_active,
                    or_(User.recovery_at.is_(None), User.recovery_at < now - timedelta(minutes=15)),
                    or_(User.recovery_id.is_(None), User.recovery_at < now - timedelta(days=1)),
                )
                .values(recovery_id=secrets.token_hex(16), recovery_at=now)
                .returning(User.id)
            )
            await session.commit()
    except SQLAlchemyError:
        logger.warning("Could not queue recovery notice")
        return
    if created is not None:
        await notify_host()


async def notify_host() -> None:
    # The marker is only a wake-up signal. Never share account data or a recovery identifier.
    directory = os.getenv("FERELIX_WINDOWS_DATA") if os.name == "nt" else os.getenv("FERELIX_NOTICE_DIR")
    if directory:
        try:
            await asyncio.to_thread((Path(directory) / "admin-notice").touch)
        except OSError:
            logger.warning("Desktop notification unavailable")

    await unraid.notify()
