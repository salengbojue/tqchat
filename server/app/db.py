"""数据库引擎与会话（SQLAlchemy 异步）。"""
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import DATABASE_URL

engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncSession:
    """FastAPI 依赖：每请求一个会话。"""
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """建表（开发/部署首启用；生产可换 Alembic）。"""
    from .models import Base

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
