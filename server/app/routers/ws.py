"""WebSocket 消息通道 —— 可靠性协议核心。

协议（JSON，均含 type 字段）：

客户端 → 服务端:
  {"type":"ping"}                                    心跳 → 回 pong
  {"type":"msg.send","client_msg_id","conv_key","content","msg_type"}
                                                     发消息 → 回 msg.ack
  {"type":"msg.delivered","msg_id"}                  接收端确认收到 → 触发 msg.status(delivered)
  {"type":"msg.read","conv_key","up_to_seq"}         接收端上报已读 → 触发 msg.status(read)
  {"type":"sync","last_seq":{conv_key: seq}}         连接后补推：离线队列 + 各会话 last_seq 之后的消息

服务端 → 客户端:
  {"type":"pong"}
  {"type":"msg.ack","client_msg_id","msg_id","seq","created_ts"}      发送中→已发送
  {"type":"msg.new", ...message...}                                   新消息（实时或离线补推）
  {"type":"msg.status","conv_key","msg_id","client_msg_id","status"}  已送达/已读 回执
  {"type":"error","code","detail"}

不丢不重的实现（单一事实来源 = 数据库）：
- 去重：messages 表 (conversation_id, client_msg_id) 唯一索引；重复发送幂等返回原 ack
- 有序：seq 由 Conversation.last_seq 在同一事务内递增
- 不丢不重：每条消息必落库；接收端每次连接/重连后用本地 last_seq 做 sync 补推，
  服务端只补推 seq > last_seq 的消息 —— 不会丢，也天然不会重复
"""
import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import HEARTBEAT_TIMEOUT, MAX_MESSAGE_LEN, SYNC_BATCH_SIZE
from ..conversations import get_or_create_conversation
from ..db import SessionLocal
from ..kv import KV
from ..models import Conversation, Message, User
from ..security import decode_token
from ..db import get_session as _get_session_dep  # noqa: F401
from .auth import get_user_by_id
from ..ws_common import message_to_out
from ..ws_manager import manager

router = APIRouter(tags=["ws"])

_kv: KV | None = None


def set_ws_kv(kv: KV) -> None:
    global _kv
    _kv = kv


async def _send_msg_new(user_id: int, msg: Message, conv_key: str) -> None:
    """实时推送一条消息（仅在线时）。离线场景由 sync(seq 补推) 保证送达。"""
    payload = {"type": "msg.new", **message_to_out(msg, conv_key, user_id).model_dump()}
    if manager.is_connected(user_id):
        await manager.send_json(user_id, payload)


async def _push_status(conv_key: str, msg: Message, status: str) -> None:
    await manager.send_json(msg.sender_id, {
        "type": "msg.status",
        "conv_key": conv_key,
        "msg_id": msg.id,
        "client_msg_id": msg.client_msg_id,
        "status": status,
    })


async def _handle_msg_send(session: AsyncSession, user: User, data: dict) -> None:
    client_msg_id = str(data.get("client_msg_id") or "")
    content = str(data.get("content") or "")
    if not client_msg_id:
        await manager.send_json(user.id, {"type": "error", "code": "bad_request", "detail": "缺少 client_msg_id"})
        return
    if not content or len(content) > MAX_MESSAGE_LEN:
        await manager.send_json(user.id, {"type": "error", "code": "bad_request", "detail": "消息为空或超长"})
        return

    conv_key = str(data.get("conv_key") or "")
    try:
        lo, hi = conv_key.split(":")[1:3]
        peer_a, peer_b = int(lo), int(hi)
    except (ValueError, IndexError):
        await manager.send_json(user.id, {"type": "error", "code": "bad_request", "detail": "conv_key 格式错误"})
        return
    if user.id not in (peer_a, peer_b):
        await manager.send_json(user.id, {"type": "error", "code": "forbidden", "detail": "会话不属于当前用户"})
        return

    conv = await get_or_create_conversation(session, peer_a, peer_b)

    # 去重：同 client_msg_id 幂等返回原 ack
    existing = await session.execute(
        select(Message).where(
            Message.conversation_id == conv.id,
            Message.client_msg_id == client_msg_id,
        )
    )
    dup = existing.scalar_one_or_none()
    if dup:
        await manager.send_json(user.id, {
            "type": "msg.ack", "client_msg_id": client_msg_id, "msg_id": dup.id,
            "seq": dup.seq, "created_ts": int(dup.created_at.timestamp()), "dedup": True,
        })
        return

    conv.last_seq += 1
    msg = Message(
        conversation_id=conv.id,
        seq=conv.last_seq,
        client_msg_id=client_msg_id,
        sender_id=user.id,
        msg_type=data.get("msg_type") or "text",
        content=content,
    )
    session.add(msg)
    await session.commit()
    await session.refresh(msg)

    # ACK 发送者：发送中 → 已发送
    await manager.send_json(user.id, {
        "type": "msg.ack", "client_msg_id": client_msg_id, "msg_id": msg.id,
        "seq": msg.seq, "created_ts": int(msg.created_at.timestamp()),
    })
    # 推送接收者
    recipient = conv.user_b_id if user.id == conv.user_a_id else conv.user_a_id
    await _send_msg_new(recipient, msg, conv.conv_key)


async def _handle_delivered(session: AsyncSession, user: User, data: dict) -> None:
    msg_id = data.get("msg_id")
    if not msg_id:
        return
    msg = await session.get(Message, int(msg_id))
    if not msg:
        return
    conv = await session.get(Conversation, msg.conversation_id)
    if not conv or user.id not in (conv.user_a_id, conv.user_b_id):
        return
    if msg.sender_id == user.id:
        return  # 自己的消息不产生送达回执
    if msg.delivered_at is None:
        msg.delivered_at = datetime.now(timezone.utc)
        await session.commit()
        await _push_status(conv.conv_key, msg, "delivered")


async def _handle_read(session: AsyncSession, user: User, data: dict) -> None:
    conv_key = str(data.get("conv_key") or "")
    up_to_seq = int(data.get("up_to_seq") or 0)
    try:
        lo, hi = conv_key.split(":")[1:3]
        a, b = int(lo), int(hi)
    except (ValueError, IndexError):
        return
    if user.id not in (a, b):
        return
    conv = await get_or_create_conversation(session, a, b)
    peer_id = conv.user_b_id if user.id == conv.user_a_id else conv.user_a_id

    result = await session.execute(
        select(Message).where(
            Message.conversation_id == conv.id,
            Message.sender_id == peer_id,
            Message.seq <= up_to_seq,
            Message.read_at.is_(None),
        )
    )
    msgs = list(result.scalars().all())
    if not msgs:
        return
    now = datetime.now(timezone.utc)
    for m in msgs:
        if m.delivered_at is None:
            m.delivered_at = now
        m.read_at = now
    await session.commit()
    last = max(msgs, key=lambda m: m.seq)
    await _push_status(conv.conv_key, last, "read")


async def _handle_sync(session: AsyncSession, user: User, data: dict) -> None:
    """离线补推：按本地 last_seq 查库补齐（单一事实来源，幂等不重）。"""
    last_seq_map: dict[str, int] = data.get("last_seq") or {}
    for conv_key, local_seq in last_seq_map.items():
        try:
            lo, hi = conv_key.split(":")[1:3]
            a, b = int(lo), int(hi)
        except (ValueError, IndexError):
            continue
        if user.id not in (a, b):
            continue
        conv = await get_or_create_conversation(session, a, b)
        q = (
            select(Message)
            .where(
                Message.conversation_id == conv.id,
                Message.seq > int(local_seq),
                Message.sender_id != user.id,
            )
            .order_by(Message.seq.asc())
            .limit(SYNC_BATCH_SIZE)
        )
        result = await session.execute(q)
        for m in result.scalars().all():
            payload = {"type": "msg.new", **message_to_out(m, conv.conv_key, user.id).model_dump()}
            await manager.send_json(user.id, payload)

    await manager.send_json(user.id, {"type": "sync.done"})


HANDLERS = {
    "msg.send": _handle_msg_send,
    "msg.delivered": _handle_delivered,
    "msg.read": _handle_read,
    "sync": _handle_sync,
}


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket, token: str = Query(...)):
    # 握手鉴权
    try:
        payload = decode_token(token)
        user_id = int(payload["sub"])
    except Exception:
        await ws.close(code=4001)
        return
    async with SessionLocal() as session:
        user = await get_user_by_id(session, user_id)
        if not user or user.disabled:
            await ws.close(code=4001)
            return

    await manager.connect(user.id, ws)
    if _kv:
        await _kv.set_online(user.id)

    last_recv = {"ts": datetime.now(timezone.utc).timestamp()}
    watchdog = asyncio.create_task(_heartbeat_watch(ws, last_recv))
    try:
        while True:
            raw = await ws.receive_text()
            last_recv["ts"] = datetime.now(timezone.utc).timestamp()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await manager.send_json(user.id, {"type": "error", "code": "bad_json", "detail": "消息不是合法 JSON"})
                continue
            mtype = data.get("type")
            if mtype == "ping":
                await manager.send_json(user.id, {"type": "pong"})
                continue
            handler = HANDLERS.get(mtype)
            if not handler:
                await manager.send_json(user.id, {"type": "error", "code": "unknown_type", "detail": f"未知消息类型 {mtype}"})
                continue
            async with SessionLocal() as session:
                await handler(session, user, data)
    except WebSocketDisconnect:
        pass
    finally:
        watchdog.cancel()
        await manager.disconnect(user.id, ws)
        if _kv:
            await _kv.set_offline(user.id)


async def _heartbeat_watch(ws: WebSocket, last_recv: dict) -> None:
    """超过 HEARTBEAT_TIMEOUT 未收到任何帧则断开，触发客户端重连。"""
    try:
        while True:
            await asyncio.sleep(HEARTBEAT_TIMEOUT)
            idle = datetime.now(timezone.utc).timestamp() - last_recv["ts"]
            if idle > HEARTBEAT_TIMEOUT:
                await ws.close(code=4002)
                return
    except asyncio.CancelledError:
        pass
