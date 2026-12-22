"""WebSocket 连接管理：心跳 + 指数退避自动重连 + 上线即 sync 补推。

回调（由 UI 层设置，均在网络任务线程内调用，UI 层需自行切回主循环更新）：
  on_message(conv_key, data)      收到新消息(msg.new)
  on_status(conv_key, msg_id, status)  状态回执(msg.status)
  on_ack(msg)                     发送回执(msg.ack)：发送中→已发送
  on_conn_state(state)            connected / disconnected / reconnecting
"""
import asyncio
import json
import uuid

import websockets

from config import ws_url
from store import Store


class Connection:
    PING_INTERVAL = 25
    BACKOFF_MAX = 30

    def __init__(self, server: str, token: str, store: Store):
        self._server = server
        self._token = token
        self.store = store
        self.ws = None
        self._task: asyncio.Task | None = None
        self._running = False
        self.on_message = None
        self.on_status = None
        self.on_ack = None
        self.on_conn_state = None
        self.on_call = None          # 通话信令（call.* 全量透传）

    def start(self):
        self._running = True
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass

    async def _run(self):
        backoff = 1
        while self._running:
            try:
                if self.on_conn_state:
                    self.on_conn_state("connecting" if backoff == 1 else "reconnecting")
                async with websockets.connect(ws_url(self._server, self._token),
                                              ping_interval=None, close_timeout=2) as ws:
                    self.ws = ws
                    backoff = 1
                    if self.on_conn_state:
                        self.on_conn_state("connected")
                    # 上线即补推
                    await ws.send(json.dumps({"type": "sync", "last_seq": self.store.last_seq}))
                    ping_task = asyncio.create_task(self._pinger(ws))
                    try:
                        async for raw in ws:
                            await self._dispatch(json.loads(raw))
                    finally:
                        ping_task.cancel()
                        self.ws = None
            except asyncio.CancelledError:
                return
            except Exception:
                pass
            if not self._running:
                return
            if self.on_conn_state:
                self.on_conn_state("reconnecting")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.BACKOFF_MAX)

    async def _pinger(self, ws):
        while True:
            await asyncio.sleep(self.PING_INTERVAL)
            try:
                await ws.send(json.dumps({"type": "ping"}))
            except Exception:
                return

    async def _dispatch(self, data: dict):
        t = data.get("type")
        if t and t.startswith("call."):
            if self.on_call:
                self.on_call(data)
            return
        if t == "msg.new":
            conv_key = data["conv_key"]
            if not self.store.add_incoming(conv_key, data):
                # 自动确认送达
                try:
                    await self.ws.send(json.dumps({"type": "msg.delivered", "msg_id": data["msg_id"]}))
                except Exception:
                    pass
                if self.on_message:
                    self.on_message(conv_key, data)
        elif t == "msg.ack":
            acked = self.store.on_ack(data["client_msg_id"], data["msg_id"], data["seq"])
            if acked and self.on_ack:
                self.on_ack(acked)
        elif t == "msg.status":
            if self.on_status:
                self.on_status(data["conv_key"], data["msg_id"], data["status"])

    async def send_text(self, conv_key: str, content: str, client_msg_id: str | None = None) -> str:
        client_msg_id = client_msg_id or uuid.uuid4().hex
        await self.ws.send(json.dumps({
            "type": "msg.send", "client_msg_id": client_msg_id,
            "conv_key": conv_key, "content": content, "msg_type": "text",
        }))
        return client_msg_id

    async def send_media(self, conv_key: str, msg_type: str, media_id: int,
                         content: str = "", client_msg_id: str | None = None) -> str:
        client_msg_id = client_msg_id or uuid.uuid4().hex
        await self.ws.send(json.dumps({
            "type": "msg.send", "client_msg_id": client_msg_id,
            "conv_key": conv_key, "content": content, "msg_type": msg_type, "media_id": media_id,
        }))
        return client_msg_id

    async def mark_read(self, conv_key: str):
        up_to = self.store.last_seq.get(conv_key, 0)
        if up_to and self.ws:
            try:
                await self.ws.send(json.dumps({"type": "msg.read", "conv_key": conv_key, "up_to_seq": up_to}))
            except Exception:
                pass

    # ---------- 通话信令 ----------

    async def send_call(self, payload: dict):
        """发送 call.* 信令帧。"""
        if self.ws:
            try:
                await self.ws.send(json.dumps(payload))
            except Exception:
                pass
