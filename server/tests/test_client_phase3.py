"""阶段 3 客户端协议层无头测试：真实 Connection 类跑通话信令全流程。

验证（无 WebRTC 媒体，仅信令）：
- Connection.on_call 回调能收到 call.incoming/accepted/sdp/ice/hangup
- Connection.send_call 发送 invite/accept/sdp/ice/hangup 正常
- 信令不干扰消息通道（消息收发仍正常）
"""
import asyncio
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ["TQCHAT_REDIS_URL"] = ""
os.environ["TQCHAT_DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp}/test.db"
os.environ["TQCHAT_MEDIA_DIR"] = _tmp
os.environ.pop("TQCHAT_SERVER", None)

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENT_DIR = os.path.join(SERVER_DIR, "..", "client")
sys.path.insert(0, SERVER_DIR)
sys.path.insert(0, CLIENT_DIR)

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from app.db import init_db  # noqa: E402
from app.main_app import build_app  # noqa: E402
from app.seed import seed  # noqa: E402

s = socket.socket()
s.bind(("127.0.0.1", 0))
PORT = s.getsockname()[1]
s.close()
BASE = f"http://127.0.0.1:{PORT}"

asyncio.run(init_db())
asyncio.run(seed())

cfg = uvicorn.Config(build_app(), host="127.0.0.1", port=PORT, log_level="error")
srv = uvicorn.Server(cfg)
threading.Thread(target=srv.run, daemon=True).start()
for _ in range(50):
    try:
        httpx.get(f"{BASE}/health", timeout=1)
        break
    except Exception:
        time.sleep(0.2)

from api import Api  # noqa: E402
from connection import Connection  # noqa: E402
from store import Store  # noqa: E402

import config as client_config  # noqa: E402

client_config.load_server_url()
client_config.SERVER_URL = BASE
client_config.save_server_url(BASE)


class CallRecorder:
    def __init__(self):
        self.events: list[dict] = []
        self.got = asyncio.Event()

    def __call__(self, data):
        self.events.append(data)
        self.got.set()

    async def wait_for(self, want_type, timeout=6):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for e in self.events:
                if e.get("type") == want_type:
                    return e
            try:
                await asyncio.wait_for(self.got.wait(), timeout=max(0.1, deadline - time.time()))
            except (asyncio.TimeoutError, TimeoutError):
                break
            self.got.clear()
        raise AssertionError(f"未收到 {want_type}，已收到: {[e.get('type') for e in self.events]}")


async def main():
    api_a, api_b = Api(), Api()
    await api_a.login("alice", "123456")
    await api_b.login("bob", "123456")
    uid_a, uid_b = api_a.user_id, api_b.user_id

    store_a, store_b = Store(), Store()
    conn_a = Connection(BASE, api_a.token, store_a)
    conn_b = Connection(BASE, api_b.token, store_b)
    rec_a, rec_b = CallRecorder(), CallRecorder()
    conn_a.on_call = rec_a
    conn_b.on_call = rec_b
    conn_a.start()
    conn_b.start()
    # 等两个连接真正建立（ws 非空）
    for _ in range(50):
        if conn_a.ws and conn_b.ws:
            break
        await asyncio.sleep(0.2)
    assert conn_a.ws and conn_b.ws, "连接未建立"
    await asyncio.sleep(0.5)

    # 1. alice 呼叫 bob
    cid = "call-test-1"
    await conn_a.send_call({"type": "call.invite", "call_id": cid, "target_user_id": uid_b, "media": "video"})
    inc = await rec_b.wait_for("call.incoming")
    assert inc["from_user_id"] == uid_a and inc["media"] == "video", inc
    assert inc["from_name"] == "Alice", inc["from_name"]
    print("[1] bob 收到 call.incoming（含主叫名）OK")

    await rec_a.wait_for("call.ringing")
    print("[2] alice 收到 call.ringing OK")

    # 2. bob 接听
    await conn_b.send_call({"type": "call.accept", "call_id": cid})
    await rec_a.wait_for("call.accepted")
    print("[3] bob 接听 → alice 收到 call.accepted OK")

    # 3. SDP/ICE 交换
    await conn_a.send_call({"type": "call.sdp", "call_id": cid, "sdp": {"type": "offer", "sdp": "v=0..."}})
    await rec_b.wait_for("call.sdp")
    await conn_b.send_call({"type": "call.sdp", "call_id": cid, "sdp": {"type": "answer", "sdp": "v=0..."}})
    await rec_a.wait_for("call.sdp")
    await conn_a.send_call({"type": "call.ice", "call_id": cid,
                            "candidate": {"candidate": "candidate:1 x", "sdp_mid": "0", "sdp_mline_index": 0}})
    await rec_b.wait_for("call.ice")
    await conn_b.send_call({"type": "call.ice", "call_id": cid,
                            "candidate": {"candidate": "candidate:2 y", "sdp_mid": "0", "sdp_mline_index": 0}})
    await rec_a.wait_for("call.ice")
    print("[4] SDP/ICE 经 Connection 双向流转 OK")

    # 4. 信令不干扰消息：alice 发文本，bob 正常收到
    conv_key = store_a.conv_key_for(uid_a, uid_b)
    await conn_a.send_text(conv_key, "通话期间的消息")
    deadline = time.time() + 6
    got_msg = False
    while time.time() < deadline and not got_msg:
        if conn_b.store.messages(conv_key):
            got_msg = True
        await asyncio.sleep(0.2)
    assert got_msg, "通话期间消息未送达"
    print("[5] 通话期间消息通道正常 OK")

    # 5. 挂断
    await conn_a.send_call({"type": "call.hangup", "call_id": cid, "reason": "bye"})
    hp = await rec_b.wait_for("call.hangup")
    assert hp["reason"] == "bye", hp
    print("[6] 挂断 → bob 收到 call.hangup OK")

    await conn_a.stop()
    await conn_b.stop()
    srv.should_exit = True
    print("\n✅ 客户端通话信令协议层测试全部通过")


if __name__ == "__main__":
    asyncio.run(main())
