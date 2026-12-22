"""TQchat 通知扩展 —— Python 控件侧。

控件类型名 "TqNotify" 与 Dart 侧 extension.dart 的分发字符串对应。

用法（登录成功后挂一个 Service 控件）：
    notifier = TqNotify()
    notifier.on_notification_tap = handler
    page.services.append(notifier)   # Flet 1.x 服务控件放 services 列表

    await notifier.init()            # 创建通知渠道（幂等，每次启动调用一次）
    granted = await notifier.request_permission()   # Android 13+/iOS 权限
    await notifier.show_message("张三", "你好呀")    # 普通消息通知
    await notifier.start_keepalive("TQchat", "连接保持中")  # 前台服务保活
    await notifier.stop_keepalive()
"""
from dataclasses import dataclass
from typing import Optional

import flet as ft

__all__ = [
    "TqNotify",
    "TqNotifyTapEvent",
]


@dataclass
class TqNotifyTapEvent(ft.Event["TqNotify"]):
    """用户点击了一条通知（app 已被系统拉到前台）。"""

    notification_id: int = -1
    payload: str = ""


@ft.control("TqNotify")
class TqNotify(ft.Service):
    """通知与保活服务控件：本地消息通知 + Android 前台服务常驻保活。"""

    on_notification_tap: Optional[ft.EventHandler[TqNotifyTapEvent]] = None

    async def init(self):
        """创建通知渠道并完成插件初始化（幂等）。"""
        await self._invoke_method("init")

    async def request_permission(self) -> bool:
        """请求通知权限（Android 13+ / iOS）。返回是否已授予。"""
        return bool(await self._invoke_method("request_permission"))

    async def permission_granted(self) -> bool:
        """当前通知权限是否已授予。"""
        return bool(await self._invoke_method("permission_granted"))

    async def show_message(self, title: str, body: str, payload: str = ""):
        """显示一条消息通知（高优先级、有声、可点击唤起 app）。"""
        await self._invoke_method("show_message", arguments={
            "title": title, "body": body, "payload": payload,
        })

    async def start_keepalive(self, title: str, body: str):
        """启动 Android 前台服务（常驻通知 + WAKE_LOCK），保持进程不被冻结。

        iOS 无前台服务概念，调用为 no-op。
        """
        await self._invoke_method("start_keepalive", arguments={
            "title": title, "body": body,
        })

    async def stop_keepalive(self):
        """停止前台保活服务。"""
        await self._invoke_method("stop_keepalive")
