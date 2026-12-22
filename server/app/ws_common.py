"""消息序列化工具（REST 与 WS 共用）。"""
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Media, Message
from .schemas import MessageOut


def message_to_out(m: Message, conv_key: str, viewer_id: int, media: Media | None = None) -> MessageOut:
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
        media_id=m.media_id,
        media_url=f"/media/{m.media_id}" if m.media_id else None,
        media_mime=media.mime if media else None,
        media_size=media.size if media else None,
        media_duration_ms=media.duration_ms if media else None,
        media_filename=media.filename if media else None,
    )


async def message_to_out_with_media(session: AsyncSession, m: Message, conv_key: str, viewer_id: int) -> MessageOut:
    media = await session.get(Media, m.media_id) if m.media_id else None
    return message_to_out(m, conv_key, viewer_id, media)
