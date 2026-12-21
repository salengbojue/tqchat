"""历史消息 REST 接口（分页拉取 + 离线兜底）。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..conversations import get_or_create_conversation
from ..db import get_session
from ..models import Message, User
from ..routers.auth import get_current_user
from ..schemas import HistoryRequest, MessageOut
from ..ws_common import message_to_out

router = APIRouter(prefix="/messages", tags=["messages"])


@router.post("/history", response_model=list[MessageOut])
async def history(body: HistoryRequest, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    try:
        lo, hi = body.conv_key.split(":")[1:3]
        a, b = int(lo), int(hi)
    except (ValueError, IndexError):
        raise HTTPException(status_code=400, detail="conv_key 格式错误")
    if user.id not in (a, b):
        raise HTTPException(status_code=403, detail="无权访问该会话")
    conv = await get_or_create_conversation(session, a, b)

    q = select(Message).where(Message.conversation_id == conv.id)
    if body.before_seq is not None:
        q = q.where(Message.seq < body.before_seq)
    q = q.order_by(Message.seq.desc()).limit(body.limit)
    result = await session.execute(q)
    msgs = list(result.scalars().all())[::-1]  # 返回按 seq 升序
    return [message_to_out(m, conv.conv_key, user.id) for m in msgs]
