"""媒体上传与下载。

上传: POST /media  (multipart, Bearer auth) → MediaOut
下载: GET /media/{media_id}?token=JWT → 文件流
  播放控件（Image/Video/Audio）无法自定义请求头，因此下载鉴权走 query token。
"""
import secrets
import time

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import ALLOWED_MEDIA_MIME_PREFIXES, MEDIA_DIR, MAX_MEDIA_SIZE
from ..db import get_session
from ..models import Media, User
from ..routers.auth import get_current_user
from ..schemas import MediaOut

router = APIRouter(tags=["media"])


def _ext_of(filename: str, mime: str) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext and len(ext) <= 8:
        return ext
    return {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
            "audio/aac": "aac", "audio/mpeg": "mp3", "audio/wav": "wav",
            "video/mp4": "mp4"}.get(mime, "bin")


@router.post("/media", response_model=MediaOut)
async def upload_media(
    file: UploadFile = File(...),
    duration_ms: int = Form(default=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    mime = (file.content_type or "application/octet-stream").split(";")[0].strip()
    if not mime.startswith(ALLOWED_MEDIA_MIME_PREFIXES):
        raise HTTPException(status_code=415, detail=f"不支持的媒体类型: {mime}")

    data = await file.read()
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="空文件")
    if len(data) > MAX_MEDIA_SIZE:
        raise HTTPException(status_code=413, detail="文件超过大小上限")

    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    now = time.strftime("%Y%m%d")
    rel_path = f"{now}/{secrets.token_hex(12)}.{_ext_of(file.filename or '', mime)}"
    abs_path = MEDIA_DIR / rel_path
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(data)

    media = Media(
        filename=(file.filename or f"media.{_ext_of(file.filename or '', mime)}")[:256],
        mime=mime,
        size=len(data),
        path=rel_path,
        uploader_id=user.id,
        duration_ms=max(0, int(duration_ms or 0)),
    )
    session.add(media)
    await session.commit()
    await session.refresh(media)
    return MediaOut(media_id=media.id, url=f"/media/{media.id}", mime=mime,
                    size=media.size, duration_ms=media.duration_ms)


@router.get("/media/{media_id}")
async def download_media(
    media_id: int,
    token: str = Query(...),
    session: AsyncSession = Depends(get_session),
):
    """播放控件无法带 Bearer 头，用 query token 鉴权。"""
    import jwt as pyjwt

    from ..routers.auth import get_user_by_id
    from ..security import decode_token

    try:
        payload = decode_token(token)
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="无效或过期的 token")
    u = await get_user_by_id(session, int(payload["sub"]))
    if not u or u.disabled:
        raise HTTPException(status_code=401, detail="用户不存在或已禁用")

    media = await session.get(Media, media_id)
    if not media:
        raise HTTPException(status_code=404, detail="媒体不存在")
    abs_path = MEDIA_DIR / media.path
    if not abs_path.exists():
        raise HTTPException(status_code=404, detail="文件已丢失")
    return FileResponse(abs_path, media_type=media.mime, filename=media.filename)
