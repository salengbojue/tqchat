"""本地消息存储：内存消息表 + last_seq 持久化（断线重连/重启后的补推依据）。"""
import json
import time
from pathlib import Path

_SEQ_FILE = Path.home() / ".tqchat_lastseq.json"


def _load_last_seq() -> dict[str, int]:
    try:
        return json.loads(_SEQ_FILE.read_text("utf-8"))
    except Exception:
        return {}


def save_last_seq(data: dict[str, int]) -> None:
    try:
        _SEQ_FILE.write_text(json.dumps(data), "utf-8")
    except Exception:
        pass


def media_fields(src: dict) -> dict:
    return {
        "media_id": src.get("media_id"),
        "media_url": src.get("media_url"),
        "media_mime": src.get("media_mime"),
        "media_size": src.get("media_size"),
        "media_duration_ms": src.get("media_duration_ms"),
        "media_filename": src.get("media_filename"),
    }


class Store:
    """按会话组织消息。每条: dict(msg_id, seq, sender_id, content, client_msg_id, ts, status, msg_type, media…)"""

    def __init__(self) -> None:
        self.convs: dict[str, list[dict]] = {}
        self.unread: dict[str, int] = {}
        self.groups: dict[str, dict] = {}  # conv_key -> {name, member_ids, owner_id}
        self.last_seq: dict[str, int] = _load_last_seq()

    def conv_key_for(self, my_id: int, peer_id: int) -> str:
        lo, hi = sorted((my_id, peer_id))
        return f"s:{lo}:{hi}"

    def messages(self, conv_key: str) -> list[dict]:
        return self.convs.setdefault(conv_key, [])

    def is_group(self, conv_key: str) -> bool:
        return conv_key.startswith("g:")

    def add_outgoing(self, conv_key: str, client_msg_id: str, content: str,
                     msg_type: str = "text", media: dict | None = None) -> dict:
        msg = {"msg_id": None, "seq": None, "sender_id": -1, "content": content,
               "client_msg_id": client_msg_id, "ts": int(time.time()), "status": "sending",
               "msg_type": msg_type, **media_fields(media or {})}
        self.messages(conv_key).append(msg)
        return msg

    def add_incoming(self, conv_key: str, data: dict) -> bool:
        """返回是否为重复消息（按 msg_id 判定）。"""
        msgs = self.messages(conv_key)
        if any(m["msg_id"] == data["msg_id"] for m in msgs):
            return True
        msgs.append({
            "msg_id": data["msg_id"], "seq": data["seq"], "sender_id": data["sender_id"],
            "content": data["content"], "client_msg_id": data["client_msg_id"],
            "ts": data["created_ts"], "status": "received",
            "msg_type": data.get("msg_type", "text"),
            **media_fields(data),
        })
        self.last_seq[conv_key] = max(self.last_seq.get(conv_key, 0), data["seq"])
        save_last_seq(self.last_seq)
        return False

    def on_ack(self, client_msg_id: str, msg_id: int, seq: int) -> dict | None:
        for msgs in self.convs.values():
            for m in msgs:
                if m["client_msg_id"] == client_msg_id and m["status"] == "sending":
                    m["msg_id"], m["seq"], m["status"] = msg_id, seq, "sent"
                    return m
        return None

    def on_status(self, conv_key: str, msg_id: int, status: str) -> dict | None:
        for m in self.messages(conv_key):
            if m["msg_id"] == msg_id:
                m["status"] = status
                return m
        return None

    def fill_history(self, conv_key: str, items: list[dict]) -> None:
        msgs = self.messages(conv_key)
        known = {m["msg_id"] for m in msgs if m["msg_id"]}
        for it in reversed(items):  # 服务端升序返回
            if it["msg_id"] in known:
                continue
            msgs.insert(0, {
                "msg_id": it["msg_id"], "seq": it["seq"], "sender_id": it["sender_id"],
                "content": it["content"], "client_msg_id": it["client_msg_id"],
                "ts": it["created_ts"], "msg_type": it.get("msg_type", "text"),
                "status": "read" if it["read"] else ("delivered" if it["delivered"] else "sent"),
                **media_fields(it),
            })
            self.last_seq[conv_key] = max(self.last_seq.get(conv_key, 0), it["seq"])
        save_last_seq(self.last_seq)
