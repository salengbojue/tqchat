"""REST API 封装（httpx）。"""
import mimetypes
import os

import httpx

from config import load_server_url, SERVER_URL


def _server() -> str:
    return SERVER_URL or load_server_url()


class Api:
    def __init__(self) -> None:
        self.token: str = ""
        self.user_id: int = 0
        self.username: str = ""
        self.display_name: str = ""
        self.role: str = "user"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def login(self, username: str, password: str) -> dict:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{_server()}/auth/login", json={"username": username, "password": password})
            r.raise_for_status()
            data = r.json()
        self.token = data["access_token"]
        self.user_id = data["user_id"]
        self.username = data["username"]
        self.display_name = data["display_name"]
        self.role = data["role"]
        return data

    async def logout(self) -> None:
        if self.token:
            try:
                async with httpx.AsyncClient(timeout=5) as c:
                    await c.post(f"{_server()}/auth/logout", headers=self._headers())
            except Exception:
                pass
        self.token = ""

    async def contacts(self) -> list[dict]:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{_server()}/users/contacts", headers=self._headers())
            r.raise_for_status()
            return r.json()

    async def history(self, conv_key: str, before_seq: int | None = None, limit: int = 50) -> list[dict]:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{_server()}/messages/history", headers=self._headers(),
                             json={"conv_key": conv_key, "before_seq": before_seq, "limit": limit})
            r.raise_for_status()
            return r.json()

    # ---- 媒体 ----

    async def upload_media(self, file_path: str, duration_ms: int = 0) -> dict:
        filename = os.path.basename(file_path)
        mime = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        async with httpx.AsyncClient(timeout=120) as c:
            with open(file_path, "rb") as f:
                r = await c.post(
                    f"{_server()}/media",
                    headers=self._headers(),
                    files={"file": (filename, f, mime)},
                    data={"duration_ms": str(duration_ms)},
                )
            r.raise_for_status()
            return r.json()

    def media_url(self, media_id: int) -> str:
        """带 token 的媒体下载地址（Image/Video/Audio 控件用）。"""
        return f"{_server()}/media/{media_id}?token={self.token}"

    # ---- 群聊 ----

    async def create_group(self, name: str, member_ids: list[int]) -> dict:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{_server()}/groups", headers=self._headers(),
                             json={"name": name, "member_ids": member_ids})
            r.raise_for_status()
            return r.json()

    async def my_groups(self) -> list[dict]:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{_server()}/groups", headers=self._headers())
            r.raise_for_status()
            return r.json()
