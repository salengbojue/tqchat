"""WebSocket 连接管理：user_id → 活跃连接（支持同一用户多端在线）。"""
import asyncio
import json
from collections import defaultdict

from fastapi import WebSocket


class ConnectionManager:
    def __init__(self) -> None:
        self._conns: dict[int, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def connect(self, user_id: int, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._conns[user_id].add(ws)

    async def disconnect(self, user_id: int, ws: WebSocket) -> None:
        async with self._lock:
            self._conns[user_id].discard(ws)
            if not self._conns[user_id]:
                del self._conns[user_id]

    def is_connected(self, user_id: int) -> bool:
        return bool(self._conns.get(user_id))

    async def send_json(self, user_id: int, payload: dict) -> bool:
        """推送给该用户所有在线端。全部失败返回 False。"""
        raw = json.dumps(payload, ensure_ascii=False)
        conns = list(self._conns.get(user_id, ()))
        delivered = False
        for ws in conns:
            try:
                await ws.send_text(raw)
                delivered = True
            except Exception:
                await self.disconnect(user_id, ws)
        return delivered


manager = ConnectionManager()
