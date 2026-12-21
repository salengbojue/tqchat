"""REST API 封装（httpx）。"""
import httpx

from config import SERVER_URL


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
            r = await c.post(f"{SERVER_URL}/auth/login", json={"username": username, "password": password})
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
                    await c.post(f"{SERVER_URL}/auth/logout", headers=self._headers())
            except Exception:
                pass
        self.token = ""

    async def contacts(self) -> list[dict]:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{SERVER_URL}/users/contacts", headers=self._headers())
            r.raise_for_status()
            return r.json()

    async def history(self, conv_key: str, before_seq: int | None = None, limit: int = 50) -> list[dict]:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{SERVER_URL}/messages/history", headers=self._headers(),
                             json={"conv_key": conv_key, "before_seq": before_seq, "limit": limit})
            r.raise_for_status()
            return r.json()
