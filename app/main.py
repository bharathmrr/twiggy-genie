"""One process serves the Commerce API, the MCP server at /mcp, and the Genie web app."""
import asyncio
import contextlib

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .api import router as api_router
from .db import Base, engine
from .genie_api import router as genie_router
from .mcp_server import mcp

mcp_app = mcp.streamable_http_app()


_started: asyncio.Event | None = None
_lock = asyncio.Lock()


def _prepare_db():
    Base.metadata.create_all(engine)
    with engine.connect() as c:
        empty = c.exec_driver_sql("select count(*) from restaurants").scalar() == 0
    if empty:
        from .seed import load
        load(reset=False)


async def _run_mcp_forever(ready: asyncio.Event):
    async with mcp.session_manager.run():
        ready.set()
        await asyncio.Event().wait()


async def ensure_started():
    """Start the DB and the MCP session manager once per process.

    Serverless hosts like Vercel may not send ASGI lifespan events, so this also runs on the first request."""
    global _started
    if _started is not None and _started.is_set():
        return
    async with _lock:
        if _started is None:
            await asyncio.to_thread(_prepare_db)
            _started = asyncio.Event()
            asyncio.get_running_loop().create_task(_run_mcp_forever(_started))
        await _started.wait()


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    await ensure_started()
    yield


app = FastAPI(title="Twiggy", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["Mcp-Session-Id"])


@app.middleware("http")
async def _startup_guard(request, call_next):
    await ensure_started()
    return await call_next(request)


app.include_router(api_router)
app.include_router(genie_router)

WEB = config.ROOT / "web"
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB / "index.html")


# MCP last: it serves /mcp and the OAuth protected-resource metadata.
app.mount("/", mcp_app)
