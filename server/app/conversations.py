"""会话工具：conv_key 规则与获取/创建。"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Conversation


def make_conv_key(user_a: int, user_b: int) -> str:
    lo, hi = sorted((user_a, user_b))
    return f"s:{lo}:{hi}"


async def get_or_create_conversation(session: AsyncSession, user_a: int, user_b: int) -> Conversation:
    key = make_conv_key(user_a, user_b)
    result = await session.execute(select(Conversation).where(Conversation.conv_key == key))
    conv = result.scalar_one_or_none()
    if conv:
        return conv
    lo, hi = sorted((user_a, user_b))
    conv = Conversation(conv_key=key, user_a_id=lo, user_b_id=hi, type="single")
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv
