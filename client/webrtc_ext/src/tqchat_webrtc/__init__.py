"""TQchat WebRTC 通话扩展 —— Python 控件侧。

控件类型名 "WebRTCCall" 与 Dart 侧 extension.dart 的分发字符串对应。

用法（在通话视图中挂一个控件，音频通话时视频渲染区自然隐藏）：
    call = WebRTCCall(expand=True)
    call.on_ice_candidate = handler    # ICE candidate → 发给对端
    call.on_connection_state = handler # 连接状态变化
    call.on_remote_ready = handler     # 远端媒体流就绪
    page.overlay.append(call) 或放进视图
    await call.start("video", ICE_SERVERS)
    offer = await call.create_offer()  # {"type": "offer", "sdp": "..."}
"""
from dataclasses import dataclass
from typing import Optional

import flet as ft

__all__ = [
    "WebRTCCall",
    "WebRTCIceCandidateEvent",
    "WebRTCConnectionStateEvent",
    "WebRTCErrorEvent",
]


@dataclass
class WebRTCIceCandidateEvent(ft.Event["WebRTCCall"]):
    """本端产生新的 ICE candidate（需要发送给对端）。"""

    candidate: str = ""
    sdp_mid: Optional[str] = None
    sdp_mline_index: Optional[int] = None


@dataclass
class WebRTCConnectionStateEvent(ft.Event["WebRTCCall"]):
    """PeerConnection 连接状态变化。state: new/connecting/connected/failed/disconnected/closed"""

    state: str = ""


@dataclass
class WebRTCErrorEvent(ft.Event["WebRTCCall"]):
    """WebRTC 层错误（如麦克风/相机权限失败）。"""

    message: str = ""


@ft.control("WebRTCCall")
class WebRTCCall(ft.LayoutControl):
    """WebRTC 音视频通话控件：渲染本地（小窗）与远端（全屏）视频。"""

    show_local: bool = True
    """是否显示本地画面（画中画）。"""

    show_remote: bool = True
    """是否显示远端画面（全屏）。纯语音通话两个都设 False。"""

    mirror_local: bool = True
    """本地画面是否镜像（前置摄像头习惯）。"""

    fit: ft.BoxFit = ft.BoxFit.COVER
    """视频缩放方式。"""

    fill_color: ft.ColorValue = ft.Colors.BLACK
    """视频区背景色。"""

    on_ice_candidate: Optional[ft.EventHandler[WebRTCIceCandidateEvent]] = None
    on_connection_state: Optional[ft.EventHandler[WebRTCConnectionStateEvent]] = None
    on_remote_ready: Optional[ft.ControlEventHandler["WebRTCCall"]] = None
    on_error: Optional[ft.EventHandler[WebRTCErrorEvent]] = None

    async def start(self, media: str, ice_servers: list[dict]):
        """申请麦克风/相机权限，建立 PeerConnection 与本地渲染。"""
        await self._invoke_method("start", arguments={"media": media, "ice_servers": ice_servers})

    async def create_offer(self) -> dict:
        """创建 offer 并 setLocalDescription，返回 {"type","sdp"}。"""
        return await self._invoke_method("create_offer")

    async def create_answer(self) -> dict:
        """（收到 offer 并 set_remote_description 后）创建 answer，返回 {"type","sdp"}。"""
        return await self._invoke_method("create_answer")

    async def set_remote_description(self, sdp_type: str, sdp: str):
        """设置远端 SDP（offer 或 answer）。"""
        await self._invoke_method("set_remote_description", arguments={"type": sdp_type, "sdp": sdp})

    async def add_ice_candidate(self, candidate: str, sdp_mid: Optional[str], sdp_mline_index: Optional[int]):
        """添加对端 ICE candidate。"""
        await self._invoke_method("add_ice_candidate", arguments={
            "candidate": candidate, "sdp_mid": sdp_mid, "sdp_mline_index": sdp_mline_index,
        })

    async def set_audio_enabled(self, enabled: bool):
        """静音/取消静音本端麦克风。"""
        await self._invoke_method("set_audio_enabled", arguments={"enabled": enabled})

    async def set_video_enabled(self, enabled: bool):
        """开关本端摄像头画面（不影响连接）。"""
        await self._invoke_method("set_video_enabled", arguments={"enabled": enabled})

    async def switch_camera(self):
        """前后摄像头切换。"""
        await self._invoke_method("switch_camera")

    async def dispose(self):
        """关闭 PeerConnection、释放摄像头/麦克风与渲染器。通话结束必须调用。"""
        await self._invoke_method("dispose")
