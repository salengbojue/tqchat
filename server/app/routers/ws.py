"""WebSocket 消息通道 —— 可靠性协议核心。

协议（JSON，均含 type 字段）：

客户端 → 服务端:
  {"type":"ping"}                                    心跳 → 回 pong
  {"type":"msg.send","client_msg_id","conv_key","content","msg_type","media_id"}
                                                     发消息 → 回 msg.ack
  {"type":"msg.delivered","msg_id"}                  接收端确认收到 → 触发 msg.status(delivered)
  {"type":"msg.read","conv_key","up_to_seq"}         接收端上报已读 → 触发 msg.status(read)
  {"type":"sync","last_seq":{conv_key: seq}}         连接后补推：各会话 last_seq 之后的消息

服务端 → 客户端:
  {"type":"pong"}
  {"type":"msg.ack","client_msg_id","msg_id","seq","created_ts"}      发送中→已发送
  {"type":"msg.new", ...message...}                                   新消息（实时或离线补推）
  {"type":"msg.status","conv_key","msg_id","client_msg_id","status"}  已送达/已读 回执
  {"type":"error","code","detail"}

conv_key 支持单聊 s:{a}:{b} 与群聊 g:{群会话id}。
状态回执语义：单聊 = 对端确认；群聊 = 全部其他成员确认后聚合推给发送者
（逐成员回执存 MessageReceipt）。

通话信令（call.* 前缀）：见 app/calls.py 模块注释 —— 服务端纯中继，
SDP/ICE 在两端之间交换，忙线/超时/掉线由服务端状态机处理。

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
from ..conversations import (
    get_group_conv,
    get_or_create_conversation,
    group_member_ids,
    is_group_member,
)
from ..db import SessionLocal
from ..models import Conversation, GroupMember, Message, MessageReceipt, User
from ..security import decode_token
from ..ws_common import message_to_out_with_media
from ..ws_manager import manager

router = APIRouter(tags=["ws"])

_kv = None


def set_ws_kv(kv) -> None:
    global _kv
    _kv = kv


async def _send_msg_new(user_id: int, msg: Message, conv_key: str, session: AsyncSession) -> None:
    """实时推送一条消息（仅在线时）。离线场景由 sync(seq 补推) 保证送达。"""
    out = await message_to_out_with_media(session, msg, conv_key, user_id)
    payload = {"type": "msg.new", **out.model_dump()}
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


async def _resolve_conv(
    session: AsyncSession, user: User, conv_key: str
) -> tuple[Conversation | None, list[int]]:
    """解析 conv_key 并校验归属。返回 (会话, 其他成员id列表)；无权返回 (None, [])。"""
    if conv_key.startswith("s:"):
        try:
            lo, hi = conv_key.split(":")[1:3]
            peer_a, peer_b = int(lo), int(hi)
        except (ValueError, IndexError):
            return None, []
        if user.id not in (peer_a, peer_b):
            return None, []
        conv = await get_or_create_conversation(session, peer_a, peer_b)
        peer = conv.user_b_id if user.id == conv.user_a_id else conv.user_a_id
        return conv, [peer]
    if conv_key.startswith("g:"):
        try:
            gid = int(conv_key.split(":")[1])
        except (ValueError, IndexError):
            return None, []
        conv = await get_group_conv(session, gid)
        if not conv or not await is_group_member(session, conv, user.id):
            return None, []
        members = await group_member_ids(session, conv.id)
        return conv, [m for m in members if m != user.id]
    return None, []


async def _handle_msg_send(session: AsyncSession, user: User, data: dict) -> None:
    client_msg_id = str(data.get("client_msg_id") or "")
    msg_type = str(data.get("msg_type") or "text")
    content = str(data.get("content") or "")
    media_id = data.get("media_id")
    if not client_msg_id:
        await manager.send_json(user.id, {"type": "error", "code": "bad_request", "detail": "缺少 client_msg_id"})
        return
    if msg_type == "text" and (not content or len(content) > MAX_MESSAGE_LEN):
        await manager.send_json(user.id, {"type": "error", "code": "bad_request", "detail": "消息为空或超长"})
        return
    if msg_type != "text" and not media_id:
        await manager.send_json(user.id, {"type": "error", "code": "bad_request", "detail": "媒体消息缺少 media_id"})
        return

    conv_key = str(data.get("conv_key") or "")
    conv, peers = await _resolve_conv(session, user, conv_key)
    if conv is None:
        await manager.send_json(user.id, {"type": "error", "code": "forbidden", "detail": "会话不存在或不属于当前用户"})
        return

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
        msg_type=msg_type,
        content=content,
        media_id=int(media_id) if media_id else None,
    )
    session.add(msg)
    await session.commit()
    await session.refresh(msg)

    # ACK 发送者：发送中 → 已发送
    await manager.send_json(user.id, {
        "type": "msg.ack", "client_msg_id": client_msg_id, "msg_id": msg.id,
        "seq": msg.seq, "created_ts": int(msg.created_at.timestamp()),
    })
    # 推送其他成员（单聊 1 人，群聊 N-1 人）
    for peer in peers:
        await _send_msg_new(peer, msg, conv.conv_key, session)


async def _group_all_status(session: AsyncSession, msg: Message, peers: list[int], status: str) -> bool:
    """群消息：所有其他成员的回执是否都达到 status（delivered/read）。"""
    attr = "delivered_at" if status == "delivered" else "read_at"
    result = await session.execute(
        select(MessageReceipt).where(
            MessageReceipt.message_id == msg.id,
            MessageReceipt.user_id.in_(peers),
        )
    )
    receipts = {r.user_id: r for r in result.scalars().all()}
    for pid in peers:
        r = receipts.get(pid)
        if r is None or getattr(r, attr) is None:
            return False
    return True


async def _set_receipt(session: AsyncSession, msg: Message, user_id: int, peers: list[int],
                       delivered: bool, read: bool, conv_key: str) -> None:
    """更新一个成员的群回执，并按聚合结果给发送者推状态。"""
    if user_id == msg.sender_id:
        return
    result = await session.execute(
        select(MessageReceipt).where(
            MessageReceipt.message_id == msg.id,
            MessageReceipt.user_id == user_id,
        )
    )
    receipt = result.scalar_one_or_none()
    if receipt is None:
        receipt = MessageReceipt(message_id=msg.id, user_id=user_id)
        session.add(receipt)
    now = datetime.now(timezone.utc)
    if delivered and receipt.delivered_at is None:
        receipt.delivered_at = now
    if read:
        if receipt.delivered_at is None:
            receipt.delivered_at = now
        receipt.read_at = now
    await session.commit()
    await session.refresh(receipt)

    # 聚合推送给发送者：delivered 优先级低于 read
    if await _group_all_status(session, msg, peers, "delivered"):
        await _push_status(conv_key, msg, "delivered")
    if read and await _group_all_status(session, msg, peers, "read"):
        await _push_status(conv_key, msg, "read")


async def _handle_delivered(session: AsyncSession, user: User, data: dict) -> None:
    msg_id = data.get("msg_id")
    if not msg_id:
        return
    msg = await session.get(Message, int(msg_id))
    if not msg:
        return
    conv = await session.get(Conversation, msg.conversation_id)
    if not conv:
        return
    if msg.sender_id == user.id:
        return  # 自己的消息不产生送达回执
    if conv.type == "single":
        if user.id not in (conv.user_a_id, conv.user_b_id):
            return
        if msg.delivered_at is None:
            msg.delivered_at = datetime.now(timezone.utc)
            await session.commit()
            await _push_status(conv.conv_key, msg, "delivered")
    else:
        if not await is_group_member(session, conv, user.id):
            return
        peers = [m for m in await group_member_ids(session, conv.id) if m != msg.sender_id]
        await _set_receipt(session, msg, user.id, peers, delivered=True, read=False, conv_key=conv.conv_key)


async def _handle_read(session: AsyncSession, user: User, data: dict) -> None:
    conv_key = str(data.get("conv_key") or "")
    up_to_seq = int(data.get("up_to_seq") or 0)
    conv, peers = await _resolve_conv(session, user, conv_key)
    if conv is None:
        return

    if conv.type == "single":
        peer_id = peers[0]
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
    else:
        # 群聊：把该会话内 seq<=up_to_seq 的他人消息全部标记已读
        result = await session.execute(
            select(Message).where(
                Message.conversation_id == conv.id,
                Message.sender_id != user.id,
                Message.seq <= up_to_seq,
            )
        )
        now = datetime.now(timezone.utc)
        changed: list[Message] = []
        for m in result.scalars().all():
            rr = await session.execute(
                select(MessageReceipt).where(
                    MessageReceipt.message_id == m.id,
                    MessageReceipt.user_id == user.id,
                )
            )
            receipt = rr.scalar_one_or_none()
            if receipt is None:
                receipt = MessageReceipt(message_id=m.id, user_id=user.id)
                session.add(receipt)
            if receipt.delivered_at is None:
                receipt.delivered_at = now
            receipt.read_at = now
            changed.append(m)
        await session.commit()
        # 给每个消息的原发送者推送聚合状态（只对包含本成员变化的消息）
        for m in changed:
            all_peers = [u for u in await group_member_ids(session, conv.id) if u != m.sender_id]
            if await _group_all_status(session, m, all_peers, "read"):
                await _push_status(conv.conv_key, m, "read")


async def _handle_sync(session: AsyncSession, user: User, data: dict) -> None:
    """离线补推：按本地 last_seq 查库补齐（单一事实来源，幂等不重）。"""
    last_seq_map: dict[str, int] = data.get("last_seq") or {}
    for conv_key, local_seq in last_seq_map.items():
        conv, _peers = await _resolve_conv(session, user, conv_key)
        if conv is None:
            continue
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
            await _send_msg_new(user.id, m, conv.conv_key, session)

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
        from .auth import get_user_by_id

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
            if mtype and mtype.startswith("call."):
                from .. import calls

                await calls.handle_call_message(user.id, data)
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
        from .. import calls

        await calls.cleanup_user_calls(user.id)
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
