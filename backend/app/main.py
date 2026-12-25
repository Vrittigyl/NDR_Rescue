import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.db import init_db
from app.privacy import install_pii_log_filter

load_dotenv()

from app.api.ops import chat_router, ops_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    install_pii_log_filter()
    init_db()
    try:
        yield
    finally:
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