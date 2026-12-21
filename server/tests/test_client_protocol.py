"""客户端协议层无头测试：用 client 的真实类（Api/Store/Connection）连真实服务端。

模拟 alice 向 bob 发消息、bob 收到并确认送达/已读。
"""
import asyncio
import os
import sys

os.environ["TQCHAT_SERVER"] = "http://127.0.0.1:8765"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "client")))

from api import Api  # noqa: E402
from connection import Connection  # noqa: E402
from store import Store  # noqa: E402


async def main():
    api_a, api_b = Api(), Api()
    await api_a.login("alice", "123456")
    await api_b.login("bob", "123456")

    # 通讯录
    contacts = await api_a.contacts()
    names = [c["display_name"] for c in contacts]
    assert any("Bob" in n for n in names), f"通讯录缺少 Bob: {names}"
    print("[1] 通讯录 OK:", names)

    store_a, store_b = Store(), Store()
    received: list[dict] = []
    states: list[str] = []

    async def run_side(api, store, tag):
        conn = Connection(os.environ["TQCHAT_SERVER"], api.token, store)
        if tag == "b":
            conn.on_message = lambda conv, d: received.append(d)
        conn.on_conn_state = lambda s: states.append(f"{tag}:{s}")
        conn.start()
        return conn

    conn_a, conn_b = await asyncio.gather(
        run_side(api_a, store_a, "a"), run_side(api_b, store_b, "b"))
    await asyncio.sleep(1.5)
    assert "a:connected" in states and "b:connected" in states, states
    print("[2] 双端连接 OK")

    conv_key = store_a.conv_key_for(api_a.user_id, api_b.user_id)

    # alice 发消息（与 UI 相同路径：先入本地 store（sending），再经连接发送）
    import uuid as _uuid

    cmid = _uuid.uuid4().hex
    store_a.add_outgoing(conv_key, cmid, "你好 Bob，这是协议层测试")
    await conn_a.send_text(conv_key, "你好 Bob，这是协议层测试", client_msg_id=cmid)
    # 等 ack 与投递
    for _ in range(50):
        await asyncio.sleep(0.2)
        acked = [m for m in store_a.messages(conv_key) if m["status"] in ("sent", "delivered", "read")]
        if acked:
            break
    assert acked, "alice 未收到 ack"
    print("[3] 发送→ack OK:", acked[0]["status"])

    for _ in range(50):
        await asyncio.sleep(0.2)
        if received:
            break
    assert received, "bob 未收到消息"
    assert any(r["content"] == "你好 Bob，这是协议层测试" for r in received), received
    # 首条可能是 sync 补推的历史消息（本地 last_seq 落后时），属预期行为
    print("[4] bob 实时收到消息 OK（含补推", len(received), "条）")

    # 历史 REST 一致性
    hist = await api_a.history(conv_key)
    assert any(h["content"] == "你好 Bob，这是协议层测试" for h in hist)
    print("[5] 历史 REST OK, 共", len(hist), "条")

    await conn_a.stop()
    await conn_b.stop()
    print("ALL CLIENT PROTOCOL TESTS PASSED")


asyncio.run(main())
