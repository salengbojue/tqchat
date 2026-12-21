"""KV 抽象：在线状态 / 待推送队列。

统一接口，两个实现：
- RedisKV: 生产用（TQCHAT_REDIS_URL 配置）
- MemoryKV: 单进程开发兜底，行为等价（本机无 Redis 时自动使用）
"""
import asyncio
from typing import Protocol


class KV(Protocol):
    async def set_online(self, user_id: int) -> None: ...
    async def set_offline(self, user_id: int) -> None: ...
    async def is_online(self, user_id: int) -> bool: ...
    async def online_users(self) -> list[int]: ...
    async def enqueue_offline(self, user_id: int, payload: str) -> None: ...
    async def pop_offline_batch(self, user_id: int, limit: int) -> list[str]: ...
    async def offline_len(self, user_id: int) -> int: ...


class MemoryKV:
    """单进程实现：开发与测试环境。"""

    def __init__(self) -> None:
        self._online: set[int] = set()
        self._queues: dict[int, asyncio.Queue] = {}
        self._lock = asyncio.Lock()

    def _queue(self, user_id: int) -> asyncio.Queue:
        if user_id not in self._queues:
            self._queues[user_id] = asyncio.Queue()
        return self._queues[user_id]

    async def set_online(self, user_id: int) -> None:
        async with self._lock:
            self._online.add(user_id)

    async def set_offline(self, user_id: int) -> None:
        async with self._lock:
            self._online.discard(user_id)

    async def is_online(self, user_id: int) -> bool:
        return user_id in self._online

    async def online_users(self) -> list[int]:
        return list(self._online)

    async def enqueue_offline(self, user_id: int, payload: str) -> None:
        self._queue(user_id).put_nowait(payload)

    async def pop_offline_batch(self, user_id: int, limit: int) -> list[str]:
        out = []
        q = self._queue(user_id)
        while len(out) < limit:
            try:
                out.append(q.get_nowait())
            except asyncio.QueueEmpty:
                break
        return out

    async def offline_len(self, user_id: int) -> int:
        return self._queue(user_id).qsize()


class RedisKV:
    """生产实现（redis.asyncio）。"""

    ONLINE_KEY = "tqchat:online"
    OFFLINE_KEY_FMT = "tqchat:offline:{user_id}"

    def __init__(self, redis_client) -> None:
        self._r = redis_client

    async def set_online(self, user_id: int) -> None:
        await self._r.sadd(self.ONLINE_KEY, user_id)

    async def set_offline(self, user_id: int) -> None:
        await self._r.srem(self.ONLINE_KEY, user_id)

    async def is_online(self, user_id: int) -> bool:
        return bool(await self._r.sismember(self.ONLINE_KEY, user_id))

    async def online_users(self) -> list[int]:
        return [int(x) for x in await self._r.smembers(self.ONLINE_KEY)]

    async def enqueue_offline(self, user_id: int, payload: str) -> None:
        await self._r.rpush(self.OFFLINE_KEY_FMT.format(user_id=user_id), payload)

    async def pop_offline_batch(self, user_id: int, limit: int) -> list[str]:
        key = self.OFFLINE_KEY_FMT.format(user_id=user_id)
        return [x.decode() if isinstance(x, bytes) else x for x in await self._r.lpop(key, count=limit) or []]

    async def offline_len(self, user_id: int) -> int:
        return int(await self._r.llen(self.OFFLINE_KEY_FMT.format(user_id=user_id)))


async def create_kv() -> KV:
    from .config import REDIS_URL

    if REDIS_URL:
        try:
            import redis.asyncio as aioredis

            client = aioredis.from_url(REDIS_URL, decode_responses=False)
            await client.ping()
            return RedisKV(client)
        except Exception as exc:  # Redis 不可达时降级
            print(f"[kv] Redis 不可达({exc})，降级为进程内 KV")
    return MemoryKV()
