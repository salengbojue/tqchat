"""客户端配置。"""
import json
import os
from pathlib import Path

# 服务端地址：优先环境变量，其次本地配置文件（便于 APK 内改地址）
SERVER_URL = os.getenv("TQCHAT_SERVER", "")

_CONFIG_FILE = Path.home() / ".tqchat_client.json"


def load_server_url() -> str:
    global SERVER_URL
    if SERVER_URL:
        return SERVER_URL
    if _CONFIG_FILE.exists():
        try:
            SERVER_URL = json.loads(_CONFIG_FILE.read_text("utf-8")).get("server_url", "")
            return SERVER_URL
        except Exception:
            pass
    return "http://127.0.0.1:8000"


def save_server_url(url: str) -> None:
    global SERVER_URL
    SERVER_URL = url.rstrip("/")
    try:
        _CONFIG_FILE.write_text(json.dumps({"server_url": SERVER_URL}, ensure_ascii=False), "utf-8")
    except Exception:
        pass


def ws_url(server: str, token: str) -> str:
    return server.replace("http://", "ws://").replace("https://", "wss://") + f"/ws?token={token}"


# ---------- WebRTC 通话 ----------
# 公共 STUN 用于 NAT 打洞；若部署了 coturn，设置环境变量 TQCHAT_TURN=host:port@user:pass 追加 TURN 中继
ICE_SERVERS = [{"urls": "stun:stun.l.google.com:19302"}, {"urls": "stun:stun1.l.google.com:19302"}]

_turn = os.getenv("TQCHAT_TURN", "")
if _turn:
    try:
        host_port, user_pass = _turn.split("@", 1)
        user, cred = user_pass.split(":", 1)
        ICE_SERVERS.append({"urls": f"turn:{host_port}", "username": user, "credential": cred})
    except Exception:
        pass
