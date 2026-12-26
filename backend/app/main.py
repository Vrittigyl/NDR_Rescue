import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.db import SessionLocal, init_db
from app.privacy import install_pii_log_filter
from app.tms.client import TMSClient
from app.tms.polling import run_ndr_polling

load_dotenv()

from app.api.ops import chat_router, ops_router

log = logging.getLogger(__name__)
def _ndr_poll_interval_sec() -> float:
    value = os.getenv("NDR_POLL_INTERVAL_SEC", "300")
    try:
        interval = float(value)
        if interval <= 0:
            raise ValueError
        return interval
    except ValueError:
        log.warning("Invalid NDR_POLL_INTERVAL_SEC; using 300 seconds")
        return 300.0
    
@asynccontextmanager
async def lifespan(_: FastAPI):
    install_pii_log_filter()
    init_db()
    polling_task: asyncio.Task[None] | None = None
    if os.getenv("ENABLE_NDR_POLLING", "false").lower() == "true":
        api_key = os.getenv("NDR_TMS_API_KEY") or os.getenv("TMS_API_KEY")
        if not api_key:
            log.error("NDR polling is enabled but no TMS API key is configured")
        else:
            base_url = (
                os.getenv("TMS_BASE_URL")
                or os.getenv("DELLIVERY_TMS_BASE_URL")
                or os.getenv("TMS_API_BASE_URL")
                or "http://localhost:8001"
            )
            client = TMSClient(base_url, api_key)
            polling_task = asyncio.create_task(
                run_ndr_polling(client, SessionLocal, _ndr_poll_interval_sec()),
                name="ndr-polling",
            )
    try:
        yield
    finally:
        if polling_task is not None:
            polling_task.cancel()
            try:
                await polling_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001 - keep shutdown resilient to task failure
                log.error(
                    "NDR polling task stopped unexpectedly (%s)", type(exc).__name__
                )
        if os.getenv("ENABLE_EVAL_HOOKS", "false").lower() == "true":
            from app.api.eval import close_eval_clients

            await close_eval_clients()


app = FastAPI(title="Dellivery NDR Rescue", lifespan=lifespan)
app.include_router(ops_router)
app.include_router(chat_router)

if os.getenv("ENABLE_EVAL_HOOKS", "false").lower() == "true":
    from app.api.eval import router as eval_router

    app.include_router(eval_router)
else:
    @app.api_route(
        "/api/eval/{full_path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    def eval_disabled(full_path: str):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})


@app.get("/healthz")
def healthz():
    return {
        "status": "ok",
        "eval_hooks_enabled": os.getenv("ENABLE_EVAL_HOOKS", "false").lower() == "true",
    }


# Serve built Vite React app from frontend/dist
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

if FRONTEND_DIST.exists():
    app.mount(
        "/assets",
        StaticFiles(directory=FRONTEND_DIST / "assets"),
        name="assets",
    )

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        file_path = FRONTEND_DIST / full_path
        if file_path.is_file():
            return FileResponse(file_path)
        return FileResponse(FRONTEND_DIST / "index.html")