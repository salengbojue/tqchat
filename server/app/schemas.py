"""Pydantic 请求/响应模型。"""
import time

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: int
    username: str
    display_name: str
    role: str


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str
    role: str
    disabled: bool


class AdminCreateUserRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    role: str = "user"


class AdminResetPasswordRequest(BaseModel):
    password: str = Field(min_length=6, max_length=128)


class AdminSetDisabledRequest(BaseModel):
    disabled: bool


class HistoryRequest(BaseModel):
    conv_key: str
    before_seq: int | None = None  # 分页：取该 seq 之前的消息
    limit: int = Field(default=50, le=200)


class MessageOut(BaseModel):
    msg_id: int
    seq: int
    conversation_id: int
    conv_key: str
    sender_id: int
    msg_type: str
    content: str
    client_msg_id: str
    created_ts: int
    delivered: bool
    read: bool
