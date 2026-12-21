"""用户与通讯录：所有注册用户即通讯录（管理员生成账号）。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..kv import KV
from ..models import User
from ..routers.auth import get_admin_user, get_current_user
from ..schemas import AdminCreateUserRequest, AdminResetPasswordRequest, AdminSetDisabledRequest, UserOut
from ..security import hash_password

router = APIRouter(prefix="/users", tags=["users"])

_kv: KV | None = None


def set_kv(kv: KV) -> None:
    global _kv
    _kv = kv


@router.get("/contacts", response_model=list[UserOut])
async def contacts(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    """通讯录 = 全量用户列表（含在线状态）。"""
    result = await session.execute(select(User).where(User.disabled == False).order_by(User.id))  # noqa: E712
    users = result.scalars().all()
    out = []
    for u in users:
        uo = UserOut(id=u.id, username=u.username, display_name=u.display_name, role=u.role, disabled=u.disabled)
        out.append(uo)
    # 附加在线状态
    resp = []
    for uo in out:
        online = await _kv.is_online(uo.id) if _kv else False
        resp.append({**uo.model_dump(), "online": online})
    return resp


# ---- 管理接口 ----

admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(get_admin_user)])


@admin_router.get("/users", response_model=list[UserOut])
async def list_users(session: AsyncSession = Depends(get_session)):
    result = await session.execute(select(User).order_by(User.id))
    return result.scalars().all()


@admin_router.post("/users", response_model=UserOut)
async def create_user(body: AdminCreateUserRequest, session: AsyncSession = Depends(get_session)):
    """用户注册入口：仅管理员可生成账号。"""
    exists = await session.execute(select(User).where(User.username == body.username))
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="用户名已存在")
    user = User(
        username=body.username,
        display_name=body.display_name,
        password_hash=hash_password(body.password),
        role=body.role if body.role in ("user", "admin") else "user",
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return UserOut(id=user.id, username=user.username, display_name=user.display_name, role=user.role, disabled=user.disabled)


@admin_router.post("/users/{user_id}/reset-password")
async def reset_password(user_id: int, body: AdminResetPasswordRequest, session: AsyncSession = Depends(get_session)):
    user = await session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    user.password_hash = hash_password(body.password)
    await session.commit()
    return {"ok": True}


@admin_router.post("/users/{user_id}/disabled")
async def set_disabled(user_id: int, body: AdminSetDisabledRequest, session: AsyncSession = Depends(get_session)):
    user = await session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    user.disabled = body.disabled
    await session.commit()
    return {"ok": True}
