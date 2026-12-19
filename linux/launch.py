"""Entrypoint of the systemd service. Keep writable state outside the package."""

import asyncio
import os
import sqlite3
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent
DATA = Path("/var/lib/ferelix")
DB = DATA / "ferelix.db"
SOCKET = Path("/run/ferelix/upgrade.sock")
sys.path[:0] = [str(SERVER), str(SERVER.parent / "packages")]
os.environ.update(
    DATABASE_URL=f"sqlite+aiosqlite:///{DB}",
    FERELIX_GPU_CACHE=str(DATA / "gpu.json"),
    FERELIX_SECRET_KEY_FILE=str(DATA / ".secret_key"),
    FERELIX_PROFILE_IMAGE_DIR=str(DATA / "images"),
    FERELIX_METADATA_DIR=str(DATA / "metadata"),
    FERELIX_THUMBNAIL_DIR=str(DATA / "thumbnails"),
    FERELIX_TRANSCODE_DIR=str(DATA / "transcode"),
    FERELIX_LOG_PATH=str(DATA / "logs/ferelix.log"),
    FERELIX_FFMPEG_PATH=str(SERVER.parent / "bin/ffmpeg"),
)


def migrate():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from alembic import command

    config = Config(str(SERVER / "alembic.ini"))
    config.set_main_option("script_location", str(SERVER / "alembic"))
    if DB.is_file():
        with sqlite3.connect(DB) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone():
                revisions = {row[0] for row in db.execute("SELECT version_num FROM alembic_version")}
                if revisions != set(ScriptDirectory.from_config(config).get_heads()):
                    backup = DATA / "pre-migration.tmp"
                    with sqlite3.connect(backup) as target:
                        db.backup(target)
                    target.close()
                    backup.replace(DATA / "pre-migration.db")
        db.close()
    command.upgrade(config, "head")


async def serve():
    import uvicorn
    from sqlalchemy import select
    from starlette.requests import HTTPConnection

    from app.database import async_session_maker
    from app.main import app
    from app.models import PlaybackSession
    from app.services.discovery import discoverable
    from app.services.setup import is_setup_complete
    from app.services.windows_native import local

    host = os.getenv("FERELIX_HOST", "0.0.0.0")
    port = int(os.getenv("FERELIX_PORT", "8659"))
    initialized = await is_setup_complete()
    writes = 0
    loop = asyncio.get_running_loop()
    paused_until = 0

    async def prepare(_reader, writer):
        nonlocal paused_until
        # Freeze new writes before checking active sessions. An abandoned
        # transaction must not permanently lock out the server.
        try:
            if writes or loop.time() < paused_until:
                return
            paused_until = loop.time() + 30
            try:
                async with async_session_maker() as session:
                    active = await session.scalar(
                        select(PlaybackSession.id).where(PlaybackSession.active_filter()).limit(1)
                    )
                if active:
                    paused_until = 0
                    return
                writer.write(b"1")
                await writer.drain()
            except Exception:
                paused_until = 0
                raise
        finally:
            writer.close()

    async def guarded(scope, receive, send):
        nonlocal writes
        if scope["type"] == "lifespan":
            return await app(scope, receive, send)
        writing = scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS")
        if (writing and loop.time() < paused_until) or (not initialized and not local(HTTPConnection(scope))):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close"})
            await send({"type": "http.response.start", "status": 503, "headers": []})
            return await send({"type": "http.response.body", "body": b""})
        writes += int(writing)
        try:
            await app(scope, receive, send)
        finally:
            writes -= int(writing)

    async def announce():
        nonlocal initialized
        while not initialized:
            await asyncio.sleep(2)
            initialized = await is_setup_complete()
        if host == "0.0.0.0" and os.getenv("FERELIX_DISCOVERY", "1") == "1":
            os.environ["FERELIX_MDNS_PORT"] = str(port)
            await discoverable()

    config = uvicorn.Config(guarded, host=host, port=port, proxy_headers=False, timeout_graceful_shutdown=20)
    async with await asyncio.start_unix_server(prepare, path=SOCKET):
        discovery = asyncio.create_task(announce())
        try:
            await uvicorn.Server(config).serve()
        finally:
            discovery.cancel()
            await asyncio.gather(discovery, return_exceptions=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["reset-admin"]:
        from app.reset_admin import main

        main()
    else:
        migrate()
        asyncio.run(serve())
