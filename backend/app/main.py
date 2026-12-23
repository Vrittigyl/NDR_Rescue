import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.db import init_db
from app.privacy import install_pii_log_filter

load_dotenv()


@asynccontextmanager
async def lifespan(_: FastAPI):
    install_pii_log_filter()
    init_db()
    yield


app = FastAPI(title="Dellivery NDR Rescue", lifespan=lifespan)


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