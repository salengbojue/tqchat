"""端到端可靠性测试：起真实服务（uvicorn + SQLite），两个 WebSocket 客户端互聊。

覆盖：
1. 管理员登录/建用户；用户登录
2. 在线互聊：msg.ack → msg.new → msg.delivered → msg.read 全链路
3. 去重：同 client_msg_id 重发幂等，不产生重复消息
4. 离线消息：接收端离线期间的消息，重连后 sync 补推，顺序正确、不丢不重
"""
import asyncio
import json
import os
import socket
import tempfile
import threading

import httpx
import pytest
import uvicorn
import websockets

# 必须在导入 app.* 之前设置：引擎在 import 时创建
os.environ["TQCHAT_REDIS_URL"] = ""          # 强制进程内 KV
_TEST_DIR = tempfile.mkdtemp()
os.environ["TQCHAT_DATABASE_URL"] = f"sqlite+aiosqlite:///{_TEST_DIR}/test.db"

from app.main_app import build_app  # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PORT = _free_port()
BASE = f"http://127.0.0.1:{PORT}"
WS = f"ws://127.0.0.1:{PORT}/ws"


@pytest.fixture(scope="module")
def server():
    import asyncio

    from app.seed import seed

    asyncio.run(seed())
    app = build_app()

    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()

    # 等待端口就绪
    import time

    for _ in range(50):
        try:
            httpx.get(f"{BASE}/health", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    yield srv
    srv.should_exit = True
    thread.join(timeout=5)


async def _login(client: httpx.AsyncClient, username: str, password: str) -> dict:
    r = await client.post(f"{BASE}/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


async def _recv(ws) -> dict:
    return json.loads(await asyncio.wait_for(ws.recv(), timeout=10))


class WsClient:
    def __init__(self, token: str):
        self.token = token
        self.ws = None
        self.last_seq: dict[str, int] = {}

    async def connect(self):
        self.ws = await websockets.connect(f"{WS}?token={self.token}")
        return self.ws

    async def send(self, payload: dict):
        await self.ws.send(json.dumps(payload))

    async def recv(self) -> dict:
        return await _recv(self.ws)

    async def send_and_wait_ack(self, client_msg_id: str, conv_key: str, content: str) -> dict:
        await self.send({"type": "msg.send", "client_msg_id": client_msg_id, "conv_key": conv_key, "content": content})
        while True:
            data = await self.recv()
            if data["type"] == "msg.ack" and data["client_msg_id"] == client_msg_id:
                self.last_seq[conv_key] = data["seq"]
                return data
            if data["type"] == "error":
                raise AssertionError(f"服务端错误: {data}")

    async def sync(self):
        await self.send({"type": "sync", "last_seq": dict(self.last_seq)})
        got = []
        while True:
            data = await self.recv()
            if data["type"] == "sync.done":
                return got
            if data["type"] == "msg.new":
                self.last_seq[data["conv_key"]] = max(self.last_seq.get(data["conv_key"], 0), data["seq"])
                got.append(data)


@pytest.mark.asyncio
async def test_full_reliability(server):
    admin_user = "grilladmin"
    async with httpx.AsyncClient() as client:
        # ---- 管理员登录并建两个用户 ----
        admin = await _login(client, "admin", "admin123")
        headers = {"Authorization": f"Bearer {admin['access_token']}"}
        for name in ("ta", "tb"):
            await client.post(f"{BASE}/admin/users", headers=headers,
                              json={"username": name, "display_name": name.upper(), "password": "abc12345"})
        ta = await _login(client, "ta", "abc12345")
        tb = await _login(client, "tb", "abc12345")

        conv_key = f"s:{min(ta['user_id'], tb['user_id'])}:{max(ta['user_id'], tb['user_id'])}"

        # ---- 双方上线 ----
        wa = WsClient(ta["access_token"])
        wb = WsClient(tb["access_token"])
        await wa.connect()
        await wb.connect()

        # ---- 1. 在线互聊全链路 ----
        ack = await wa.send_and_wait_ack("cmid-1", conv_key, "你好，这是第一条")
        assert ack["seq"] == 1

        got = await wb.recv()
        assert got["type"] == "msg.new" and got["content"] == "你好，这是第一条" and got["seq"] == 1
        # 接收端自动确认送达
        await wb.send({"type": "msg.delivered", "msg_id": got["msg_id"]})
        st = await wa.recv()
        assert st["type"] == "msg.status" and st["status"] == "delivered" and st["client_msg_id"] == "cmid-1"
        # 接收端上报已读
        await wb.send({"type": "msg.read", "conv_key": conv_key, "up_to_seq": 1})
        st2 = await wa.recv()
        assert st2["type"] == "msg.status" and st2["status"] == "read"

        # ---- 2. 去重：同 client_msg_id 重发 ----
        ack_dup = await wa.send_and_wait_ack("cmid-1", conv_key, "你好，这是第一条")
        assert ack_dup["seq"] == 1 and ack_dup.get("dedup") is True
        ack2 = await wa.send_and_wait_ack("cmid-2", conv_key, "第二条")
        assert ack2["seq"] == 2  # seq 没有因重复发送而跳号

        # 历史里只有 2 条
        r = await client.post(f"{BASE}/messages/history", headers={"Authorization": f"Bearer {ta['access_token']}"},
                              json={"conv_key": conv_key, "limit": 100})
        assert len(r.json()) == 2

        # ---- 3. 离线消息补推 ----
        await wb.ws.close()
        await asyncio.sleep(0.3)
        offline_cmids = [f"off-{i}" for i in range(5)]
        for i, cmid in enumerate(offline_cmids):
            await wa.send_and_wait_ack(cmid, conv_key, f"离线消息{i}")

        # bob 重连并 sync（last_seq=2）
        wb2 = WsClient(tb["access_token"])
        wb2.last_seq[conv_key] = 2
        await wb2.connect()
        missed = await wb2.sync()
        assert len(missed) == 5, f"应补推 5 条，实际 {len(missed)}"
        seqs = [m["seq"] for m in missed]
        assert seqs == sorted(seqs), "补推顺序应按 seq 升序"
        assert seqs == [3, 4, 5, 6, 7]

        # 再 sync 一次 → 不重复
        again = await wb2.sync()
        assert len(again) == 0, "sync 幂等，不应重复补推"

        # ---- 4. 越权校验：ta 不能给不属于自己的会话发消息 ----
        r = await client.post(f"{BASE}/messages/history", headers={"Authorization": f"Bearer {ta['access_token']}"},
                              json={"conv_key": "s:9999:8888", "limit": 10})
        assert r.status_code == 403

        await wa.ws.close()
        await wb2.ws.close()
