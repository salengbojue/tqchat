"""群聊 REST：创建群、我的群列表、群详情。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from ..conversations import create_group, get_group_conv, group_member_ids, is_group_member
from ..db import get_session
from ..models import User
from ..routers.auth import get_current_user
from ..schemas import GroupCreateRequest, GroupOut

router = APIRouter(prefix="/groups", tags=["groups"])


async def _group_out(session: AsyncSession, conv) -> GroupOut:
    return GroupOut(
        conv_key=conv.conv_key,
        name=conv.name,
        owner_id=conv.owner_id,
        member_ids=await group_member_ids(session, conv.id),
    )


@router.post("", response_model=GroupOut)
async def create_new_group(
    body: GroupCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """任意用户可建群；群主自动入群。"""
    conv = await create_group(session, body.name, user.id, body.member_ids)
    return await _group_out(session, conv)


@router.get("", response_model=list[GroupOut])
async def my_groups(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    from sqlalchemy import select

    from ..models import GroupMember

    result = await session.execute(
        select(GroupMember.conversation_id).where(GroupMember.user_id == user.id)
    )
    out = []
    for (cid,) in result.all():
        conv = await get_group_conv(session, cid)
        if conv:
            out.append(await _group_out(session, conv))
    return out


@router.get("/{group_id}", response_model=GroupOut)
async def group_detail(
    group_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    conv = await get_group_conv(session, group_id)
    if not conv:
        raise HTTPException(status_code=404, detail="群不存在")
    if not await is_group_member(session, conv, user.id):
        raise HTTPException(status_code=403, detail="不是群成员")
    return await _group_out(session, conv)
