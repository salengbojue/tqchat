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
    """会话（单聊/群聊）。conv_key：单聊 = s:{小id}:{大id}；群聊 = g:{群会话id}。"""
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conv_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_a_id: Mapped[int] = mapped_column(Integer, index=True, default=0)  # 单聊：较小 id；群聊：0
    user_b_id: Mapped[int] = mapped_column(Integer, index=True, default=0)  # 单聊：较大 id；群聊：0
    type: Mapped[str] = mapped_column(String(16), default="single")  # single / group
    name: Mapped[str] = mapped_column(String(64), default="")        # 群聊名称
    owner_id: Mapped[int] = mapped_column(Integer, default=0)        # 群主
    last_seq: Mapped[int] = mapped_column(BigInteger, default=0)  # 会话内最大 seq，发消息时原子+1
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GroupMember(Base):
    """群成员。"""
    __tablename__ = "group_members"
    __table_args__ = (
        UniqueConstraint("conversation_id", "user_id", name="uq_group_member"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(Integer, ForeignKey("conversations.id"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MessageReceipt(Base):
    """群聊消息的逐成员回执（单聊直接用 Message.delivered_at/read_at）。"""
    __tablename__ = "message_receipts"
    __table_args__ = (
        UniqueConstraint("message_id", "user_id", name="uq_receipt"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(Integer, ForeignKey("messages.id"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Media(Base):
    """媒体文件（图片/语音/视频）。磁盘存储，元数据入库。"""
    __tablename__ = "media"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    filename: Mapped[str] = mapped_column(String(256))   # 原始文件名
    mime: Mapped[str] = mapped_column(String(128))
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    path: Mapped[str] = mapped_column(String(512))       # 相对 MEDIA_DIR
    uploader_id: Mapped[int] = mapped_column(Integer, index=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)  # 语音/视频时长(毫秒)，客户端上报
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
    msg_type: Mapped[str] = mapped_column(String(16), default="text")  # text/image/voice/video
    content: Mapped[str] = mapped_column(Text, default="")  # 文本内容或媒体说明
    media_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("media.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RevokedToken(Base):
    """登出的 JWT 黑名单（按 jti）。"""
    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
