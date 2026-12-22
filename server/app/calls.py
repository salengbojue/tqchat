"""通话信令（WebRTC）—— 纯信令中继，不碰媒体。

媒体协商（SDP/ICE）在两个客户端之间通过本信令通道交换，
服务端只做：路由、忙线检测、状态机维护、超时与掉线清理。

协议（JSON，type 前缀 call.）：

客户端 → 服务端:
  {"type":"call.invite","call_id","target_user_id","media":"audio"|"video"}
                                                     发起呼叫 → 对端收 call.incoming
  {"type":"call.accept","call_id"}                   被叫接听 → 主叫收 call.accepted
  {"type":"call.reject","call_id","reason"}          被叫拒接 → 主叫收 call.rejected
  {"type":"call.cancel","call_id","reason"}          主叫取消(振铃未接) → 对端收 call.cancelled
  {"type":"call.hangup","call_id","reason"}          通话中挂断 → 对端收 call.hangup
  {"type":"call.sdp","call_id","sdp":{"type","sdp"}} SDP 中继（offer/answer）
  {"type":"call.ice","call_id","candidate":{"candidate","sdp_mid","sdp_mline_index"}}
                                                     ICE candidate 中继

服务端 → 客户端:
  {"type":"call.incoming","call_id","from_user_id","from_name","media"}
  {"type":"call.accepted","call_id"}
  {"type":"call.rejected","call_id","reason"}
  {"type":"call.cancelled","call_id","reason"}
  {"type":"call.hangup","call_id","reason"}
  {"type":"call.busy","call_id"}            对方正忙（已在通话中）
  {"type":"call.error","call_id","reason"}  对方不在线等
  call.sdp / call.ice 原样转发给对端

状态机: ringing --accept--> active --hangup/reject/cancel/timeout/掉线--> ended
"""
import asyncio
import uuid
from dataclasses import dataclass, field

from .db import SessionLocal
from .ws_manager import manager

RING_TIMEOUT = 45  # 振铃无人接听超时（秒）


@dataclass
class Call:
    call_id: str
    caller_id: int
    callee_id: int
    media: str
    state: str = "ringing"  # ringing / active / ended
    timeout_task: asyncio.Task | None = field(default=None, repr=False)

    def peer_of(self, user_id: int) -> int:
        return self.callee_id if user_id == self.caller_id else self.caller_id


# call_id -> Call
_calls: dict[str, Call] = {}
# user_id -> call_id（用于忙线检测与掉线清理）
_active_call_of: dict[int, str] = {}


def _pop_call(call: Call) -> None:
    _calls.pop(call.call_id, None)
    for uid in (call.caller_id, call.callee_id):
        if _active_call_of.get(uid) == call.call_id:
            _active_call_of.pop(uid, None)


async def _end_call(call: Call, notify_user_id: int, msg_type: str, reason: str) -> None:
    """结束通话并通知一方。"""
    if call.state == "ended":
        return
    call.state = "ended"
    if call.timeout_task:
        call.timeout_task.cancel()
    _pop_call(call)
    await manager.send_json(notify_user_id, {
        "type": msg_type, "call_id": call.call_id, "reason": reason,
    })


def _call_incoming_payload(call: Call, from_name: str) -> dict:
    return {
        "type": "call.incoming",
        "call_id": call.call_id,
        "from_user_id": call.caller_id,
        "from_name": from_name,
        "media": call.media,
    }


async def _ring_timeout(call: Call) -> None:
    try:
        await asyncio.sleep(RING_TIMEOUT)
    except asyncio.CancelledError:
        return
    if call.state != "ringing":
        return
    # 主叫收 rejected(超时)，被叫收 cancelled(超时)
    await _end_call(call, call.caller_id, "call.rejected", "timeout")
    await manager.send_json(call.callee_id, {
        "type": "call.cancelled", "call_id": call.call_id, "reason": "timeout",
    })


async def _handle_invite(user_id: int, data: dict) -> None:
    call_id = str(data.get("call_id") or uuid.uuid4().hex)
    target_id = int(data.get("target_user_id") or 0)
    media = data.get("media") if data.get("media") in ("audio", "video") else "audio"

    if _active_call_of.get(user_id):
        await manager.send_json(user_id, {"type": "call.busy", "call_id": call_id})
        return
    if not target_id or target_id == user_id:
        await manager.send_json(user_id, {"type": "call.error", "call_id": call_id, "reason": "bad_target"})
        return

    # 取主叫显示名（来电 UI 展示用；仅此一处需要 DB）
    from .models import User
    from sqlalchemy import select
    async with SessionLocal() as session:
        name = (await session.execute(
            select(User.display_name).where(User.id == user_id)
        )).scalar_one_or_none() or f"用户{user_id}"
    if name is None:
        await manager.send_json(user_id, {"type": "call.error", "call_id": call_id, "reason": "no_user"})
        return
    if not manager.is_connected(target_id):
        await manager.send_json(user_id, {"type": "call.error", "call_id": call_id, "reason": "offline"})
        return
    if _active_call_of.get(target_id):
        await manager.send_json(user_id, {"type": "call.busy", "call_id": call_id})
        return

    call = Call(call_id=call_id, caller_id=user_id, callee_id=target_id, media=media)
    _calls[call_id] = call
    _active_call_of[user_id] = call_id
    _active_call_of[target_id] = call_id
    call.timeout_task = asyncio.create_task(_ring_timeout(call))
    await manager.send_json(target_id, _call_incoming_payload(call, name))
    # 通知主叫"正在振铃"（accepted 之前 UI 状态）
    await manager.send_json(user_id, {"type": "call.ringing", "call_id": call_id})


async def _handle_accept(user_id: int, data: dict) -> None:
    call = _calls.get(str(data.get("call_id") or ""))
    if not call or user_id != call.callee_id or call.state != "ringing":
        return
    call.state = "active"
    if call.timeout_task:
        call.timeout_task.cancel()
        call.timeout_task = None
    await manager.send_json(call.caller_id, {"type": "call.accepted", "call_id": call.call_id})


async def _handle_reject(user_id: int, data: dict) -> None:
    call = _calls.get(str(data.get("call_id") or ""))
    if not call or user_id != call.callee_id:
        return
    reason = str(data.get("reason") or "rejected")
    await _end_call(call, call.caller_id, "call.rejected", reason)


async def _handle_cancel(user_id: int, data: dict) -> None:
    call = _calls.get(str(data.get("call_id") or ""))
    if not call or user_id != call.caller_id:
        return
    reason = str(data.get("reason") or "cancelled")
    await _end_call(call, call.callee_id, "call.cancelled", reason)


async def _handle_hangup(user_id: int, data: dict) -> None:
    call = _calls.get(str(data.get("call_id") or ""))
    if not call or user_id not in (call.caller_id, call.callee_id):
        return
    reason = str(data.get("reason") or "hangup")
    await _end_call(call, call.peer_of(user_id), "call.hangup", reason)


async def _handle_relay(user_id: int, data: dict) -> None:
    """call.sdp / call.ice：校验后原样中继给对端。"""
    call = _calls.get(str(data.get("call_id") or ""))
    if not call or user_id not in (call.caller_id, call.callee_id):
        return
    payload = {k: v for k, v in data.items() if k != "type"}
    payload["type"] = data["type"]
    await manager.send_json(call.peer_of(user_id), payload)


_CALL_HANDLERS = {
    "call.invite": _handle_invite,
    "call.accept": _handle_accept,
    "call.reject": _handle_reject,
    "call.cancel": _handle_cancel,
    "call.hangup": _handle_hangup,
    "call.sdp": _handle_relay,
    "call.ice": _handle_relay,
}


async def handle_call_message(user_id: int, data: dict) -> None:
    handler = _CALL_HANDLERS.get(data.get("type"))
    if handler:
        await handler(user_id, data)
    else:
        await manager.send_json(user_id, {
            "type": "error", "code": "unknown_type", "detail": f"未知消息类型 {data.get('type')}",
        })


async def cleanup_user_calls(user_id: int) -> None:
    """用户掉线时清理其通话：对端收 call.hangup(disconnected)。"""
    call_id = _active_call_of.get(user_id)
    if not call_id:
        return
    call = _calls.get(call_id)
    if not call:
        _active_call_of.pop(user_id, None)
        return
    await _end_call(call, call.peer_of(user_id), "call.hangup", "disconnected")
