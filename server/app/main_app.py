"""FastAPI 应用组装（入口与测试共用）。"""
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from .config import MEDIA_DIR
from .db import init_db
from .kv import create_kv
from .routers import auth, groups, media, messages, users
from .routers.ws import router as ws_router

STATIC_DIR = Path(__file__).resolve().parent / "static"


def build_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await init_db()
        kv = await create_kv()
        app.state.kv = kv
        users.set_kv(kv)
        from .routers.ws import set_ws_kv

        set_ws_kv(kv)
        yield

    app = FastAPI(title="TQchat", version="0.2.0", lifespan=lifespan)

    # 允许桌面客户端/管理页跨域
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth.router)
    app.include_router(users.router)
    app.include_router(users.admin_router)
    app.include_router(messages.router)
    app.include_router(groups.router)
    app.include_router(media.router)
    app.include_router(ws_router)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    # 内嵌 Web 管理台（浏览器访问 /admin/ui）
    @app.get("/admin/ui", include_in_schema=False)
    async def admin_ui():
        return FileResponse(STATIC_DIR / "admin.html")

    return app
