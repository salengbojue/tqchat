"""消息序列化工具（REST 与 WS 共用）。"""
from .models import Message
from .schemas import MessageOut


def message_to_out(m: Message, conv_key: str, viewer_id: int) -> MessageOut:
    return MessageOut(
        msg_id=m.id,
        seq=m.seq,
        conversation_id=m.conversation_id,
        conv_key=conv_key,
        sender_id=m.sender_id,
        msg_type=m.msg_type,
        content=m.content,
        client_msg_id=m.client_msg_id,
        created_ts=int(m.created_at.timestamp()) if m.created_at else 0,
        delivered=m.delivered_at is not None,
        read=m.read_at is not None,
    )
