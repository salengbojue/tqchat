"""历史消息 REST 接口（分页拉取 + 离线兜底）。支持单聊 s: 与群聊 g: 会话。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..conversations import get_group_conv, get_or_create_conversation, is_group_member
from ..db import get_session
from ..models import Conversation, Message, User
from ..routers.auth import get_current_user
from ..schemas import HistoryRequest, MessageOut
from ..ws_common import message_to_out_with_media

router = APIRouter(prefix="/messages", tags=["messages"])


async def _authorized_conv(session: AsyncSession, user: User, conv_key: str) -> Conversation:
    if conv_key.startswith("s:"):
        try:
            lo, hi = conv_key.split(":")[1:3]
            a, b = int(lo), int(hi)
        except (ValueError, IndexError):
            raise HTTPException(status_code=400, detail="conv_key 格式错误")
        if user.id not in (a, b):
            raise HTTPException(status_code=403, detail="无权访问该会话")
        return await get_or_create_conversation(session, a, b)
    if conv_key.startswith("g:"):
        try:
            gid = int(conv_key.split(":")[1])
        except (ValueError, IndexError):
            raise HTTPException(status_code=400, detail="conv_key 格式错误")
        conv = await get_group_conv(session, gid)
        if not conv:
            raise HTTPException(status_code=404, detail="群不存在")
        if not await is_group_member(session, conv, user.id):
            raise HTTPException(status_code=403, detail="不是群成员")
        return conv
    raise HTTPException(status_code=400, detail="conv_key 格式错误")


@router.post("/history", response_model=list[MessageOut])
async def history(body: HistoryRequest, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    conv = await _authorized_conv(session, user, body.conv_key)

    q = select(Message).where(Message.conversation_id == conv.id)
    if body.before_seq is not None:
        q = q.where(Message.seq < body.before_seq)
    q = q.order_by(Message.seq.desc()).limit(body.limit)
    result = await session.execute(q)
    msgs = list(result.scalars().all())[::-1]  # 返回按 seq 升序
    return [await message_to_out_with_media(session, m, conv.conv_key, user.id) for m in msgs]
