"""TQchat 服务端配置。

通过环境变量切换开发/生产环境：
- 开发（默认）：SQLite + 进程内 KV（本机无需安装 MySQL/Redis）
- 生产：MySQL + Redis，参考 deploy/docker-compose.yml
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# ---- 数据库 ----
# 生产示例: mysql+aiomysql://tqchat:PASSWORD@127.0.0.1:3306/tqchat?charset=utf8mb4
DATABASE_URL = os.getenv(
    "TQCHAT_DATABASE_URL",
    f"sqlite+aiosqlite:///{BASE_DIR / 'tqchat.db'}",
)

# ---- KV (Redis / 进程内兜底) ----
REDIS_URL = os.getenv("TQCHAT_REDIS_URL", "")  # 例: redis://127.0.0.1:6379/0，空则用进程内实现

# ---- JWT ----
JWT_SECRET = os.getenv("TQCHAT_JWT_SECRET", "dev-secret-change-me-in-production")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.getenv("TQCHAT_JWT_EXPIRE_HOURS", "72"))

# ---- 服务 ----
HOST = os.getenv("TQCHAT_HOST", "0.0.0.0")
PORT = int(os.getenv("TQCHAT_PORT", "8000"))

# ---- 消息 ----
MAX_MESSAGE_LEN = 4096
SYNC_BATCH_SIZE = 200          # 离线补推单批条数
HEARTBEAT_TIMEOUT = 60         # 心跳超时(秒)，超时踢连接

# ---- 媒体 ----
MEDIA_DIR = Path(os.getenv("TQCHAT_MEDIA_DIR", BASE_DIR / "media"))
MAX_MEDIA_SIZE = 50 * 1024 * 1024  # 单文件上限 50MB
ALLOWED_MEDIA_MIME_PREFIXES = ("image/", "audio/", "video/")
