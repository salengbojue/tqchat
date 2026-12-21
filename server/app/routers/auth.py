"""认证：登录 / 登出 / 当前用户 依赖。"""
from datetime import datetime, timezone

import jwt as pyjwt
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..models import RevokedToken, User
from ..schemas import LoginRequest, TokenResponse, UserOut
from ..security import create_access_token, decode_token, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])


async def get_user_by_id(session: AsyncSession, user_id: int) -> User | None:
    return await session.get(User, user_id)


async def get_current_user_ws(token: str, session: AsyncSession) -> User:
    """WebSocket 握手鉴权（query 参数传 token）。"""
    try:
        payload = decode_token(token)
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="无效或过期的 token")
    user = await get_user_by_id(session, int(payload["sub"]))
    if not user or user.disabled:
        raise HTTPException(status_code=401, detail="用户不存在或已禁用")
    return user


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少 Bearer token")
    return authorization[7:]


async def get_current_user(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> User:
    """HTTP 接口鉴权（Bearer token）。"""
    token = _bearer(authorization)
    try:
        payload = decode_token(token)
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="无效或过期的 token")
    user = await get_user_by_id(session, int(payload["sub"]))
    if not user or user.disabled:
        raise HTTPException(status_code=401, detail="用户不存在或已禁用")
    return user


async def get_admin_user(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, session: AsyncSession = Depends(get_session)):
    result = await session.execute(select(User).where(User.username == body.username))
    user = result.scalar_one_or_none()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if user.disabled:
        raise HTTPException(status_code=403, detail="账号已被禁用")
    token = create_access_token(user.id, user.role)
    return TokenResponse(
        access_token=token,
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
    )


@router.post("/logout")
async def logout(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
):
    """无状态 JWT 的登出 = jti 拉黑至自然过期。"""
    token = _bearer(authorization)
    try:
        payload = decode_token(token)
    except pyjwt.PyJWTError:
        return {"ok": True}  # token 已无效，登出视为成功
    await session.execute(
        delete(RevokedToken).where(RevokedToken.expires_at < datetime.now(timezone.utc))
    )
    session.add(RevokedToken(jti=payload["jti"], expires_at=datetime.fromtimestamp(payload["exp"], tz=timezone.utc)))
    await session.commit()
    return {"ok": True}


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)):
    return UserOut(
        id=user.id, username=user.username, display_name=user.display_name,
        role=user.role, disabled=user.disabled,
    )
