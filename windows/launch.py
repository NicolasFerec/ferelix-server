"""Entrypoint for the isolated Windows runtime (one process, one event loop)."""
import asyncio
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path

SERVER = Path(__file__).resolve().parent
BUNDLE = SERVER.parent
DATA = Path(sys.argv[1]).resolve()
PORT = int(sys.argv[2])
LAN = sys.argv[3] == "lan"
DB = DATA / "database/ferelix.db"
os.chdir(SERVER)
dll_directory = os.add_dll_directory(str(BUNDLE / "python/packages/pywin32_system32"))
for folder in ("database", "config", "backups", "logs", "runtime", "transcode"):
    (DATA / folder).mkdir(parents=True, exist_ok=True)
build = json.loads((BUNDLE / "build.json").read_text())
os.environ.update(
    DATABASE_URL="sqlite+aiosqlite:///" + DB.as_posix(),
    FERELIX_REVISION=build["revision"],
    FERELIX_REF="refs/tags/server/v" + build["version"],
    FERELIX_WINDOWS_VERSION=build["version"],
    FERELIX_WINDOWS_DATA=str(DATA),
    FERELIX_UPDATE_STATE=str(BUNDLE.parent.parent / "updates/status.json"),
    FERELIX_GPU_CACHE=str(DATA / "config/gpu.json"),
    FERELIX_SECRET_KEY_FILE=str(DATA / "config/.secret_key"),
    FERELIX_PROFILE_IMAGE_DIR=str(DATA / "images"),
    FERELIX_METADATA_DIR=str(DATA / "metadata"),
    FERELIX_THUMBNAIL_DIR=str(DATA / "thumbnails"),
    FERELIX_TRANSCODE_DIR=str(DATA / "transcode"),
    FERELIX_LOG_PATH=str(DATA / "logs/ferelix.log"),
    FERELIX_FFMPEG_PATH=str(BUNDLE / "ffmpeg/ffmpeg.exe"),
    PATH=str(BUNDLE / "ffmpeg") + os.pathsep + os.environ["PATH"],
)
os.environ.pop("FERELIX_MDNS_PORT", None)


def migrate():
    from alembic import command
    from alembic.config import Config

    config = Config(str(SERVER / "alembic.ini"))
    config.set_main_option("script_location", "alembic")
    command.upgrade(config, "head")


async def serve():
    import uvicorn
    from sqlalchemy import func, select
    from app.main import app
    from app.database import async_session_maker
    from app.models import PlaybackSession
    from app.services.setup import is_setup_complete
    from app.services.discovery import discoverable
    from app.services.windows_native import reconnect, local
    from starlette.requests import HTTPConnection
    nas = asyncio.create_task(reconnect())

    initialized = await is_setup_complete()
    draining = False
    pending = 0

    async def guarded(scope, receive, send):
        nonlocal pending
        if scope["type"] == "lifespan":
            return await app(scope, receive, send)
        if draining or (not initialized and not local(HTTPConnection(scope))):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close"})
            await send({"type": "http.response.start", "status": 503, "headers": []})
            return await send({"type": "http.response.body", "body": b""})
        writing = scope.get("method") not in ("GET", "HEAD", "OPTIONS")
        pending += int(writing)
        try:
            await app(scope, receive, send)
        finally:
            pending -= int(writing)

    config = uvicorn.Config(guarded, host="0.0.0.0" if LAN else "127.0.0.1", port=PORT,
                            proxy_headers=False, lifespan="on", access_log=False, timeout_graceful_shutdown=15)
    server = uvicorn.Server(config)
    loop = asyncio.get_running_loop()
    requests = asyncio.Queue()

    def control():
        for line in sys.stdin:
            loop.call_soon_threadsafe(requests.put_nowait, line.strip())
        loop.call_soon_threadsafe(requests.put_nowait, "stop")

    threading.Thread(target=control, daemon=True).start()

    async def monitor():
        nonlocal draining, initialized
        discovery = None
        try:
            while not server.should_exit:
                try:
                    cmd = await asyncio.wait_for(requests.get(), 2)
                except TimeoutError:
                    cmd = ""
                cmd, _, ack = cmd.partition(" ")
                if cmd == "stop":
                    server.should_exit = True
                    return
                if not server.started:
                    continue
                if not initialized:
                    initialized = await is_setup_complete()
                if LAN and initialized and discovery is None:
                    os.environ["FERELIX_MDNS_PORT"] = str(PORT)
                    discovery = asyncio.create_task(discoverable())
                if cmd == "drain" and not pending:
                    draining = True
                async with async_session_maker() as session:
                    active = await session.scalar(select(func.count()).select_from(PlaybackSession).where(
                        PlaybackSession.active_filter()))
                if active or cmd == "cancel":
                    draining = False
                print(f"FERELIX {active} {int(draining)} {ack or 0}", flush=True)
        finally:
            if discovery:
                discovery.cancel()
                await asyncio.gather(discovery, return_exceptions=True)

    task = asyncio.create_task(monitor())
    try:
        await server.serve()
    finally:
        task.cancel()
        nas.cancel()
        await asyncio.gather(task, nas, return_exceptions=True)


if __name__ == "__main__":
    if sys.argv[4:] == ["reset-admin"]:
        from app.reset_admin import main

        main()
    elif len(sys.argv) > 4:
        backup = DATA / "backups/pre-update.db"
        source, target = (DB, backup) if sys.argv[4] == "backup" else (backup, DB)
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
    else:
        migrate()
        asyncio.run(serve())
