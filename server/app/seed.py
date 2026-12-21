"""初始化数据：创建管理员账号 + 示例用户。

用法: python -m app.seed  （可用环境变量覆盖默认值）
"""
import asyncio

from sqlalchemy import select

from .db import SessionLocal, init_db
from .models import User
from .security import hash_password

ADMIN_USER = "admin"
ADMIN_PASS = "admin123"  # 首次登录后请立即修改（管理接口 /admin/users/{id}/reset-password）

SEED_USERS = [
    ("alice", "Alice", "123456"),
    ("bob", "Bob", "123456"),
    ("charlie", "Charlie", "123456"),
]


async def seed() -> None:
    await init_db()
    async with SessionLocal() as session:
        exists = await session.execute(select(User).where(User.username == ADMIN_USER))
        if not exists.scalar_one_or_none():
            session.add(User(
                username=ADMIN_USER, display_name="管理员",
                password_hash=hash_password(ADMIN_PASS), role="admin",
            ))
            print(f"[seed] 已创建管理员 {ADMIN_USER} / {ADMIN_PASS}")
        for username, display, pwd in SEED_USERS:
            exists = await session.execute(select(User).where(User.username == username))
            if not exists.scalar_one_or_none():
                session.add(User(
                    username=username, display_name=display,
                    password_hash=hash_password(pwd), role="user",
                ))
                print(f"[seed] 已创建用户 {username} / {pwd}")
        await session.commit()
    print("[seed] 完成")


if __name__ == "__main__":
    asyncio.run(seed())
