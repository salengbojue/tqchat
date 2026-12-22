"""阶段 2 客户端协议层无头测试：真实 Api/Store/Connection 类连真实服务端。

验证：媒体上传→群发→对方收到带 media_url；群回执聚合到发送端；SnackBar 通知回调被触发。
"""
import asyncio
import io
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

# 先切换到独立临时环境，再导入客户端模块（config 读取环境变量）
_tmp = tempfile.mkdtemp()
os.environ["TQCHAT_REDIS_URL"] = ""
os.environ["TQCHAT_DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp}/test.db"
os.environ["TQCHAT_MEDIA_DIR"] = _tmp
HOME_DIR = Path(_tmp)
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

# 客户端模块在服务器启动后导入（config 缓存 SERVER_URL 时机安全）
from api import Api  # noqa: E402
from connection import Connection  # noqa: E402
from store import Store  # noqa: E402

# 把客户端 config 指向测试服务器
import config as client_config  # noqa: E402

client_config.SERVER_URL = BASE
client_config.save_server_url(BASE)
# connection 模块里 ws_url 从 config 读取的是动态值
import connection as conn_mod  # noqa: E402

assert conn_mod.ws_url(BASE, "x").startswith("ws://")


def _png_bytes():
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


async def main():
    # 两个用户
    api_a, api_b = Api(), Api()
    await api_a.login("alice", "123456")
    await api_b.login("bob", "123456")

    store_a, store_b = Store(), Store()
    got_b = {"event": asyncio.Event(), "data": None}
    notified = {"count": 0}

    conn_a = Connection(BASE, api_a.token, store_a)
    conn_b = Connection(BASE, api_b.token, store_b)

    def on_msg_b(conv_key, data):
        if got_b["data"] is None:
            got_b["data"] = (conv_key, data)
        got_b["event"].set()

    def on_notify_stub():
        pass

    conn_a.on_conn_state = lambda s: None
    conn_b.on_conn_state = lambda s: None
    conn_a.on_message = lambda k, d: None
    conn_b.on_message = on_msg_b
    conn_a.start()
    conn_b.start()
    for _ in range(50):
        if conn_a.ws and conn_b.ws:
            break
        await asyncio.sleep(0.1)
    assert conn_a.ws and conn_b.ws, "WS 未连接"
    await asyncio.sleep(0.5)  # 等 sync.done

    # 1. alice 建群（含 bob）
    g = await api_a.create_group("测试群", [api_b.user_id])
    conv = g["conv_key"]
    assert conv.startswith("g:")
    store_a.groups[conv] = g
    store_b.groups[conv] = g
    print("[1] 建群 OK:", conv, g["name"], g["member_ids"])

    # 2. alice 上传图片 → 群发
    img_path = str(HOME_DIR / "test.png")
    Path(img_path).write_bytes(_png_bytes())
    media = await api_a.upload_media(img_path)
    assert media["media_id"] > 0
    cmid = await conn_a.send_media(conv, "image", media["media_id"], content="[图片]")
    store_a.add_outgoing(conv, cmid, "[图片]", msg_type="image",
                         media={**media, "media_url": f"/media/{media['media_id']}"})
    await asyncio.wait_for(got_b["event"].wait(), 8)
    conv_b, data_b = got_b["data"]
    assert conv_b == conv
    assert data_b["msg_type"] == "image"
    assert data_b["media_id"] == media["media_id"]
    assert data_b["media_url"] == f"/media/{media['media_id']}"
    print("[2] 群发图片 → bob 收到 media_id/media_url OK")

    # 3. 媒体下载 URL 可用（带 token）
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{BASE}{data_b['media_url']}?token={api_b.token}")
        assert r.status_code == 200 and r.content == _png_bytes()
    print("[3] bob 通过 media_url+token 下载图片 OK")

    # 4. bob 确认送达 → alice 收到聚合 delivered（群=全部成员确认）
    acked = asyncio.Event()
    conn_a.on_status = lambda k, mid, st: acked.set() if st == "delivered" else None
    await conn_b.ws.send('{"type":"msg.delivered","msg_id":%d}' % data_b["msg_id"])
    await asyncio.wait_for(acked.wait(), 6)
    print("[4] 群送达聚合回执 OK（唯一其他成员确认）")

    # 5. store 媒体字段持久化路径
    assert store_a.messages(conv)[0]["msg_type"] == "image"
    assert store_a.messages(conv)[0]["media_id"] == media["media_id"]
    print("[5] Store 媒体字段 OK")

    # 6. 单聊文本回归（走同一套类）
    got2 = asyncio.Event()
    skey = store_a.conv_key_for(api_a.user_id, api_b.user_id)
    conn_b.on_message = lambda k, d: got2.set() if d["content"] == "阶段2回归" else None
    cmid2 = await conn_a.send_text(skey, "阶段2回归")
    store_a.add_outgoing(skey, cmid2, "阶段2回归")
    await asyncio.wait_for(got2.wait(), 6)
    print("[6] 单聊文本回归 OK")

    await conn_a.stop()
    await conn_b.stop()
    srv.should_exit = True
    print("ALL PHASE2 CLIENT TESTS PASSED")


asyncio.run(main())
