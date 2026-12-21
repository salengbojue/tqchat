"""数据模型。

核心可靠性设计：
- Message.client_msg_id: 客户端生成 UUID，(conversation_id, client_msg_id) 唯一索引 → 不重
- Message.seq: 会话内递增序号（Conversation.last_seq 原子递增）→ 有序 + 离线补推依据
- Message.delivered_at / read_at: ACK 链四档状态（发送中由客户端本地表示）
"""
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(16), default="user")  # user / admin
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Conversation(Base):
    """1对1 会话。conv_key = 两个用户 id 升序拼接，保证会话唯一。"""
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conv_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_a_id: Mapped[int] = mapped_column(Integer, index=True)  # 较小 id
    user_b_id: Mapped[int] = mapped_column(Integer, index=True)  # 较大 id
    type: Mapped[str] = mapped_column(String(16), default="single")
    last_seq: Mapped[int] = mapped_column(BigInteger, default=0)  # 会话内最大 seq，发消息时原子+1
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "client_msg_id", name="uq_conv_client_msg"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(Integer, ForeignKey("conversations.id"), index=True)
    seq: Mapped[int] = mapped_column(BigInteger, index=True)
    client_msg_id: Mapped[str] = mapped_column(String(64))  # 客户端 UUID，去重键
    sender_id: Mapped[int] = mapped_column(Integer, index=True)
    msg_type: Mapped[str] = mapped_column(String(16), default="text")  # 二期: image/voice/video
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RevokedToken(Base):
    """登出的 JWT 黑名单（按 jti）。"""
    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
