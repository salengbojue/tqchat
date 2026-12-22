"""会话工具：conv_key 规则、单聊与群聊的获取/创建/校验。"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Conversation, GroupMember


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


async def create_group(session: AsyncSession, name: str, owner_id: int, member_ids: list[int]) -> Conversation:
    """创建群聊。群主必然是成员；成员去重。"""
    conv = Conversation(conv_key="pending", type="group", name=name, owner_id=owner_id)
    session.add(conv)
    await session.flush()  # 拿到 id
    conv.conv_key = f"g:{conv.id}"
    ids = {owner_id, *member_ids}
    for uid in ids:
        session.add(GroupMember(conversation_id=conv.id, user_id=uid))
    await session.commit()
    await session.refresh(conv)
    return conv


async def get_group_conv(session: AsyncSession, group_id: int) -> Conversation | None:
    conv = await session.get(Conversation, group_id)
    if conv and conv.type == "group":
        return conv
    return None


async def is_group_member(session: AsyncSession, conv: Conversation, user_id: int) -> bool:
    result = await session.execute(
        select(GroupMember).where(
            GroupMember.conversation_id == conv.id,
            GroupMember.user_id == user_id,
        )
    )
    return result.scalar_one_or_none() is not None


async def group_member_ids(session: AsyncSession, conv_id: int) -> list[int]:
    result = await session.execute(
        select(GroupMember.user_id).where(GroupMember.conversation_id == conv_id)
    )
    return [r[0] for r in result.all()]
