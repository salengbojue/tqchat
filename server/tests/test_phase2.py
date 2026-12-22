"""阶段 2 服务端集成测试：媒体上传/下载、群聊收发与回执聚合、单聊回归。

启动真实 uvicorn 服务，双客户端走完整协议。
"""
import asyncio
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time

import httpx
import pytest
import uvicorn
import websockets

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TQCHAT_REDIS_URL"] = ""  # 强制进程内 KV

_tmp = tempfile.mkdtemp()
os.environ["TQCHAT_DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp}/test.db"
os.environ["TQCHAT_MEDIA_DIR"] = _tmp

from app.main_app import build_app  # noqa: E402
from app.db import init_db  # noqa: E402
from app.seed import seed  # noqa: E402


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
    asyncio.run(init_db())
    asyncio.run(seed())
    app = build_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(50):
        try:
            httpx.get(f"{BASE}/health", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    yield srv
    srv.should_exit = True
    thread.join(timeout=5)


async def _login(client, username, password="123456"):
    d = (await client.post(f"{BASE}/auth/login", json={"username": username, "password": password})).json()
    return d["access_token"], d["user_id"]


async def _drain(ws, n=3, timeout=1.5):
    out = []
    for _ in range(n):
        try:
            out.append(json.loads(await asyncio.wait_for(ws.recv(), timeout)))
        except asyncio.TimeoutError:
            break
    return out


@pytest.mark.asyncio
async def test_media_upload_download(server):
    async with httpx.AsyncClient() as c:
        token, _ = await _login(c, "alice")
        # 上传 PNG
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
        r = await c.post(f"{BASE}/media", headers={"Authorization": f"Bearer {token}"},
                         files={"file": ("shot.png", io.BytesIO(png), "image/png")}, data={"duration_ms": "0"})
        assert r.status_code == 200, r.text
        media = r.json()
        assert media["mime"] == "image/png"
        assert media["url"] == f"/media/{media['media_id']}"

        # 带 token 下载
        r = await c.get(f"{BASE}{media['url']}?token={token}")
        assert r.status_code == 200
        assert r.content.startswith(b"\x89PNG")

        # 无 token 拒绝（422 = 缺参校验拦截，同样是拒绝）
        r = await c.get(f"{BASE}{media['url']}")
        assert r.status_code in (401, 403, 422)

        # 坏 token 拒绝
        r = await c.get(f"{BASE}{media['url']}?token=garbage")
        assert r.status_code == 401

        # 不支持的类型拒绝
        r = await c.post(f"{BASE}/media", headers={"Authorization": f"Bearer {token}"},
                         files={"file": ("evil.exe", io.BytesIO(b"MZ"), "application/x-msdownload")})
        assert r.status_code == 415


@pytest.mark.asyncio
async def test_group_flow(server):
    """建群 → 3 人在线收发 → 逐成员回执聚合 → 已读聚合。"""
    async with httpx.AsyncClient() as c:
        ta, ia = await _login(c, "alice")
        tb, ib = await _login(c, "bob")
        tc, ic = await _login(c, "charlie")

        # 建群：alice 群主 + bob + charlie
        r = await c.post(f"{BASE}/groups", headers={"Authorization": f"Bearer {ta}"},
                         json={"name": "项目群", "member_ids": [ib, ic]})
        assert r.status_code == 200, r.text
        g = r.json()
        assert g["conv_key"].startswith("g:")
        assert g["owner_id"] == ia
        assert set(g["member_ids"]) == {ia, ib, ic}

        # 我的群列表
        r = await c.get(f"{BASE}/groups", headers={"Authorization": f"Bearer {tb}"})
        assert any(x["conv_key"] == g["conv_key"] for x in r.json())

        # 三人连接
        wa = await websockets.connect(f"{WS}?token={ta}")
        wb = await websockets.connect(f"{WS}?token={tb}")
        wc = await websockets.connect(f"{WS}?token={tc}")
        await asyncio.sleep(0.3)
        await _drain(wa); await _drain(wb); await _drain(wc)  # 清 sync.done

        # alice 发文本
        await wa.send(json.dumps({"type": "msg.send", "client_msg_id": "g1",
                                  "conv_key": g["conv_key"], "content": "群消息1", "msg_type": "text"}))
        frames_a = await _drain(wa, 5)
        ack = next(f for f in frames_a if f["type"] == "msg.ack")
        msg_id = ack["msg_id"]
        frames_b = await _drain(wb, 5)
        frames_c = await _drain(wc, 5)
        assert any(f["type"] == "msg.new" and f["content"] == "群消息1" for f in frames_b)
        assert any(f["type"] == "msg.new" and f["content"] == "群消息1" for f in frames_c)
        # alice 自己不该收到自己的 msg.new
        assert not any(f["type"] == "msg.new" for f in frames_a)

        # bob/charlie 确认送达 → alice 收到聚合 delivered
        await wb.send(json.dumps({"type": "msg.delivered", "msg_id": msg_id}))
        await wc.send(json.dumps({"type": "msg.delivered", "msg_id": msg_id}))
        await asyncio.sleep(0.5)
        st = await _drain(wa, 5)
        assert any(f["type"] == "msg.status" and f["status"] == "delivered" and f["msg_id"] == msg_id for f in st)

        # bob 上报已读（up_to_seq=1）→ charlie 也读 → 聚合 read
        await wb.send(json.dumps({"type": "msg.read", "conv_key": g["conv_key"], "up_to_seq": 1}))
        await wc.send(json.dumps({"type": "msg.read", "conv_key": g["conv_key"], "up_to_seq": 1}))
        await asyncio.sleep(0.5)
        st = await _drain(wa, 8)
        assert any(f["type"] == "msg.status" and f["status"] == "read" and f["msg_id"] == msg_id for f in st)

        # 媒体消息：bob 上传图片并发群
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 50
        r = await c.post(f"{BASE}/media", headers={"Authorization": f"Bearer {tb}"},
                         files={"file": ("p2.png", io.BytesIO(png), "image/png")})
        mid = r.json()["media_id"]
        await wb.send(json.dumps({"type": "msg.send", "client_msg_id": "g2",
                                  "conv_key": g["conv_key"], "content": "", "msg_type": "image", "media_id": mid}))
        frames_a = await _drain(wa, 5)
        img = next(f for f in frames_a if f["type"] == "msg.new" and f["msg_type"] == "image")
        assert img["media_id"] == mid
        assert img["media_url"] == f"/media/{mid}"
        assert img["media_mime"] == "image/png"

        # 非成员发群消息被拒
        td, idd = await _login(c, "admin", "admin123")
        wd = await websockets.connect(f"{WS}?token={td}")
        await asyncio.sleep(0.2)
        await _drain(wd)
        await wd.send(json.dumps({"type": "msg.send", "client_msg_id": "g3",
                                  "conv_key": g["conv_key"], "content": "should fail"}))
        fr = await _drain(wd, 3)
        assert any(f["type"] == "error" and f["code"] == "forbidden" for f in fr)

        # 历史接口支持群会话
        r = await c.post(f"{BASE}/messages/history", headers={"Authorization": f"Bearer {tc}"},
                         json={"conv_key": g["conv_key"], "limit": 10})
        assert r.status_code == 200
        hist = r.json()
        assert len(hist) == 2
        assert hist[1]["msg_type"] == "image" and hist[1]["media_url"]

        # 离线补推：charlie 断线 → alice 发 2 条 → charlie 重连 sync 补齐
        await wc.close()
        await asyncio.sleep(0.3)
        await wa.send(json.dumps({"type": "msg.send", "client_msg_id": "g4",
                                  "conv_key": g["conv_key"], "content": "offline-1"}))
        await wa.send(json.dumps({"type": "msg.send", "client_msg_id": "g5",
                                  "conv_key": g["conv_key"], "content": "offline-2"}))
        await asyncio.sleep(0.5)
        wc2 = await websockets.connect(f"{WS}?token={tc}")
        await wc2.send(json.dumps({"type": "sync", "last_seq": {g["conv_key"]: 2}}))
        await asyncio.sleep(0.3)
        frames = await _drain(wc2, 10, timeout=2.0)
        contents = [f.get("content") for f in frames if f["type"] == "msg.new"]
        assert "offline-1" in contents and "offline-2" in contents

        for w in (wa, wb, wc2, wd):
            await w.close()


@pytest.mark.asyncio
async def test_single_chat_regression(server):
    """单聊回归：ACK/送达/已读仍然走 Message 字段（阶段1行为不变）。"""
    async with httpx.AsyncClient() as c:
        ta, ia = await _login(c, "alice")
        tb, ib = await _login(c, "bob")
        conv_key = f"s:{min(ia, ib)}:{max(ia, ib)}"
        wa = await websockets.connect(f"{WS}?token={ta}")
        wb = await websockets.connect(f"{WS}?token={tb}")
        await asyncio.sleep(0.3)
        await _drain(wa); await _drain(wb)

        await wa.send(json.dumps({"type": "msg.send", "client_msg_id": "s1",
                                  "conv_key": conv_key, "content": "单聊回归"}))
        await asyncio.sleep(0.4)
        fa = await _drain(wa, 5)
        fb = await _drain(wb, 5)
        assert any(f["type"] == "msg.ack" for f in fa)
        new = next(f for f in fb if f["type"] == "msg.new")
        await wb.send(json.dumps({"type": "msg.delivered", "msg_id": new["msg_id"]}))
        await asyncio.sleep(0.4)
        fa = await _drain(wa, 5)
        assert any(f["type"] == "msg.status" and f["status"] == "delivered" for f in fa)
        await wb.send(json.dumps({"type": "msg.read", "conv_key": conv_key, "up_to_seq": new["seq"]}))
        await asyncio.sleep(0.4)
        fa = await _drain(wa, 5)
        assert any(f["type"] == "msg.status" and f["status"] == "read" for f in fa)
        await wa.close(); await wb.close()
