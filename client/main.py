"""TQchat Flet 客户端入口（适配 Flet 1.x）—— 阶段2：媒体消息 + 群聊 + 通知。

运行: flet run client  或  python main.py
打包: flet build apk
"""
import asyncio
import tempfile
import time
import uuid

import flet as ft
from flet_audio import Audio
from flet_audio_recorder import AudioEncoder, AudioRecorder
from flet_video import Video, VideoMedia

from api import Api
from config import ICE_SERVERS, load_server_url, save_server_url
from connection import Connection
from store import Store
from tqchat_notify import TqNotify
from tqchat_webrtc import WebRTCCall

# 消息状态 → (图标, 颜色, 提示)
STATUS_ICON = {
    "sending": (ft.Icons.SCHEDULE, ft.Colors.GREY_400, "发送中"),
    "sent": (ft.Icons.DONE, ft.Colors.GREY_400, "已发送"),
    "delivered": (ft.Icons.DONE_ALL, ft.Colors.GREY_400, "已送达"),
    "read": (ft.Icons.DONE_ALL, ft.Colors.BLUE_400, "已读"),
    "received": (None, None, ""),
}

MEDIA_PREVIEW = {"image": "[图片]", "voice": "[语音]", "video": "[视频]"}


def pad(horizontal=0, vertical=0):
    return ft.Padding(left=horizontal, right=horizontal, top=vertical, bottom=vertical)


def _file_type(kind: str):
    """Flet 1.x 文件类型枚举（兼容缺失时回退字符串）。"""
    try:
        return {"image": ft.FilePickerFileType.IMAGE,
                "video": ft.FilePickerFileType.VIDEO,
                "audio": ft.FilePickerFileType.AUDIO}[kind]
    except Exception:
        return {"image": "image", "video": "video", "audio": "audio"}[kind]


class App:
    def __init__(self, page: ft.Page):
        self.page = page
        self.api = Api()
        self.store = Store()
        self.conn: Connection | None = None
        self.current_conv: str | None = None
        self.current_title: str = ""
        self.current_is_group: bool = False
        self.current_peer_id: int | None = None
        self.contacts: list[dict] = []
        self.groups: list[dict] = []
        self._input_field: ft.TextField | None = None
        self._state_chip: ft.Text | None = None
        self._msg_list: ft.ListView | None = None
        self._recording = False
        self._record_path: str | None = None
        self._record_start: float = 0
        self._record_hint: ft.Text | None = None
        self._playing_key: str | None = None   # 正在播放的语音消息标识
        self._video_ref: Video | None = None

        # 通话状态
        self.call_state: dict | None = None    # {call_id, role, media, peer_id, peer_name}
        self.call_ctrl: WebRTCCall | None = None
        self._call_status: ft.Text | None = None
        self._call_timer: ft.Text | None = None
        self._call_timer_task: asyncio.Task | None = None
        self._call_btns: list[ft.Control] = []

        page.title = "TQchat"
        page.theme_mode = ft.ThemeMode.LIGHT

        # 媒体服务控件
        self._picker = ft.FilePicker()
        self._recorder = AudioRecorder()
        self._audio = Audio()
        page.overlay.extend([self._picker, self._recorder, self._audio])

        # 通知与保活服务控件
        self._notifier = TqNotify()
        self._notifier.on_notification_tap = self._on_notification_tap
        page.overlay.append(self._notifier)
        self._app_visible = True
        page.on_app_lifecycle_state_change = self._on_app_lifecycle

    def show(self, body: ft.Control):
        self.page.controls = [body]
        self.page.update()

    def notify(self, title: str, subtitle: str):
        """新消息通知（前台 SnackBar）。"""
        try:
            self.page.show_dialog(ft.SnackBar(
                content=ft.Row([
                    ft.Icon(ft.Icons.CHAT_BUBBLE, color=ft.Colors.WHITE),
                    ft.Column([ft.Text(title, weight=ft.FontWeight.BOLD, size=14, color=ft.Colors.WHITE),
                               ft.Text(subtitle, size=12, color=ft.Colors.WHITE)], spacing=2, expand=True),
                ]),
                duration=3000,
            ))
        except Exception:
            pass

    # ---------- 登录页 ----------
    def login_view(self):
        server = ft.TextField(label="服务器地址", value=load_server_url(), expand=True)
        username = ft.TextField(label="用户名", autofocus=True)
        password = ft.TextField(label="密码", password=True, can_reveal_password=True)
        error = ft.Text(color=ft.Colors.RED_400, size=13)

        async def do_login(_=None):
            error.value = ""
            save_server_url(server.value)
            try:
                await self.api.login(username.value.strip(), password.value)
            except Exception as e:
                resp = getattr(e, "response", None)
                error.value = f"登录失败：{resp.text if resp is not None else e}"
                self.page.update()
                return
            self.start_connection()
            await self._setup_notifications()
            await self.refresh_and_rebuild()

        password.on_submit = lambda _: self.page.run_task(do_login)

        return ft.Column(
            [
                ft.Container(height=60),
                ft.Icon(ft.Icons.CHAT_BUBBLE_OUTLINE, size=64, color=ft.Colors.BLUE_400),
                ft.Text("TQchat", size=28, weight=ft.FontWeight.BOLD),
                ft.Container(height=30),
                ft.Container(server, padding=pad(horizontal=30)),
                ft.Container(username, padding=pad(horizontal=30)),
                ft.Container(password, padding=pad(horizontal=30)),
                ft.Container(
                    ft.FilledButton("登 录", width=360, height=44, on_click=do_login),
                    padding=pad(horizontal=30, vertical=10),
                ),
                error,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            expand=True,
        )

    # ---------- 主页（群聊 + 通讯录） ----------
    async def refresh_data(self):
        self.contacts = await self.api.contacts()
        try:
            self.groups = await self.api.my_groups()
        except Exception:
            self.groups = []
        for g in self.groups:
            self.store.groups[g["conv_key"]] = g

    def _unread_badge(self, conv_key: str) -> ft.Control:
        unread = self.store.unread.get(conv_key, 0)
        return ft.Container(
            ft.Text(str(unread), size=11, color=ft.Colors.WHITE),
            bgcolor=ft.Colors.RED_400, border_radius=10,
            padding=pad(horizontal=6, vertical=1),
            visible=unread > 0,
        )

    def contacts_view(self):
        header = ft.Row([
            ft.Text(self.api.display_name or self.api.username, size=18, weight=ft.FontWeight.BOLD, expand=True),
            ft.IconButton(ft.Icons.GROUP_ADD, tooltip="发起群聊", on_click=lambda _: self.show_create_group()),
            ft.IconButton(ft.Icons.REFRESH, tooltip="刷新", on_click=lambda _: self.page.run_task(self.refresh_and_rebuild)),
            ft.IconButton(ft.Icons.LOGOUT, tooltip="退出登录", on_click=lambda _: self.page.run_task(self.do_logout)),
        ])

        items: list[ft.Control] = [header, ft.Divider(height=1)]

        # 群聊列表
        if self.groups:
            items.append(ft.Container(ft.Text("群聊", size=13, color=ft.Colors.GREY_500), padding=pad(horizontal=16, vertical=4)))
            for g in sorted(self.groups, key=lambda x: x["conv_key"]):
                members = len(g.get("member_ids", []))
                items.append(ft.ListTile(
                    leading=ft.CircleAvatar(content=ft.Icon(ft.Icons.GROUPS, size=20), bgcolor=ft.Colors.BLUE_50,
                                            color=ft.Colors.BLUE_600),
                    title=ft.Row([ft.Text(g["name"], expand=True), self._unread_badge(g["conv_key"])]),
                    subtitle=ft.Text(f"{members} 人", size=12, color=ft.Colors.GREY_500),
                    on_click=lambda _, gg=g: self.page.run_task(self.open_group, gg),
                ))

        # 通讯录
        items.append(ft.Container(ft.Text("通讯录", size=13, color=ft.Colors.GREY_500), padding=pad(horizontal=16, vertical=4)))
        for u in sorted(self.contacts, key=lambda x: x["username"]):
            online = u.get("online", False)
            conv_key = self.store.conv_key_for(self.api.user_id, u["id"])
            items.append(ft.ListTile(
                leading=ft.CircleAvatar(content=ft.Text(u["display_name"][:1]), bgcolor=ft.Colors.BLUE_100,
                                        color=ft.Colors.BLUE_700),
                title=ft.Row([
                    ft.Text(u["display_name"] + ("（我）" if u["id"] == self.api.user_id else ""), expand=True),
                    self._unread_badge(conv_key),
                    ft.Container(width=8, height=8, border_radius=4,
                                 bgcolor=ft.Colors.GREEN_400 if online else ft.Colors.GREY_300),
                ]),
                subtitle=ft.Text(u["username"], size=12, color=ft.Colors.GREY_500),
                on_click=lambda _, uu=u: self.page.run_task(self.open_chat, uu),
            ))

        return ft.Column(items, scroll=ft.ScrollMode.AUTO, expand=True)

    # ---------- 建群 ----------
    def show_create_group(self):
        name_field = ft.TextField(label="群名称", autofocus=True)
        checks: list[tuple[dict, ft.Checkbox]] = []

        def confirm(_=None):
            member_ids = [u["id"] for u, cb in checks if cb.value]
            if not name_field.value.strip() or not member_ids:
                return
            self.page.run_task(self.do_create_group, name_field.value.strip(), member_ids)
            self.page.pop_dialog()

        dlg = ft.AlertDialog(
            title=ft.Text("发起群聊"),
            content=ft.Column([
                name_field,
                ft.Container(height=4),
                ft.Text("选择成员（不含自己）：", size=13, color=ft.Colors.GREY_500),
                ft.Column(
                    [ft.Row([ft.Checkbox(on_change=None), ft.Text("占位")], visible=False)]
                    + [self._member_check(u, checks) for u in self.contacts if u["id"] != self.api.user_id],
                    spacing=2, height=260, scroll=ft.ScrollMode.AUTO,
                ),
            ], tight=False, width=320, height=380),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self.page.pop_dialog()),
                ft.FilledButton("创建", on_click=confirm),
            ],
        )
        self.page.show_dialog(dlg)

    def _member_check(self, u: dict, checks: list) -> ft.Row:
        cb = ft.Checkbox()
        checks.append((u, cb))
        return ft.Row([
            ft.CircleAvatar(content=ft.Text(u["display_name"][:1]), bgcolor=ft.Colors.BLUE_100,
                            color=ft.Colors.BLUE_700, radius=14),
            ft.Text(u["display_name"], expand=True),
            cb,
        ])

    async def do_create_group(self, name: str, member_ids: list[int]):
        try:
            g = await self.api.create_group(name, member_ids)
            self.store.groups[g["conv_key"]] = g
            await self.refresh_and_rebuild()
        except Exception as e:
            self.notify("建群失败", str(e)[:80])

    # ---------- 聊天页（单聊/群聊通用） ----------
    async def open_chat(self, peer: dict):
        self.current_conv = self.store.conv_key_for(self.api.user_id, peer["id"])
        self.current_title = peer["display_name"]
        self.current_is_group = False
        self.current_peer_id = peer["id"]
        await self._enter_chat()

    async def open_group(self, group: dict):
        self.current_conv = group["conv_key"]
        self.current_title = group["name"]
        self.current_is_group = True
        await self._enter_chat()

    async def _enter_chat(self):
        try:
            items = await self.api.history(self.current_conv)
            self.store.fill_history(self.current_conv, items)
        except Exception:
            pass
        self.store.unread[self.current_conv] = 0
        if self.conn:
            try:
                await self.conn.mark_read(self.current_conv)
            except Exception:
                pass

        self._state_chip = ft.Text("", size=12, color=ft.Colors.GREY_500)
        self._record_hint = ft.Text("", size=12, color=ft.Colors.RED_400, visible=False)
        self._input_field = ft.TextField(
            hint_text="输入消息…", expand=True, border_radius=20,
            on_submit=lambda _: self.page.run_task(self.send_current),
        )
        self._msg_list = ft.ListView(expand=True, spacing=8, padding=pad(horizontal=10))

        title_row = ft.Row([
            ft.IconButton(ft.Icons.ARROW_BACK, on_click=lambda _: self.page.run_task(self.back_to_contacts)),
            ft.Text(self.current_title, size=18, weight=ft.FontWeight.BOLD, expand=True),
            self._state_chip,
        ])
        # 单聊支持通话
        self._call_btns = []
        if not self.current_is_group:
            self._call_btns = [
                ft.IconButton(ft.Icons.PHONE, tooltip="语音通话", icon_color=ft.Colors.GREEN_600,
                              on_click=lambda _: self.page.run_task(self.start_call, "audio")),
                ft.IconButton(ft.Icons.VIDEOCAM, tooltip="视频通话", icon_color=ft.Colors.BLUE_600,
                              on_click=lambda _: self.page.run_task(self.start_call, "video")),
            ]
        title_row.controls[2:2] = self._call_btns

        body = ft.Column([
            title_row,
            ft.Container(height=4),
            self._msg_list,
            self._record_hint,
            ft.Row([
                ft.IconButton(ft.Icons.IMAGE_OUTLINED, tooltip="图片", icon_color=ft.Colors.BLUE_400,
                              on_click=lambda _: self.page.run_task(self.pick_and_send_media, "image")),
                ft.IconButton(ft.Icons.VIDEOCAM_OUTLINED, tooltip="视频", icon_color=ft.Colors.BLUE_400,
                              on_click=lambda _: self.page.run_task(self.pick_and_send_media, "video")),
                ft.IconButton(self._mic_icon(), tooltip="按一次开始录音，再按发送",
                              icon_color=ft.Colors.GREY_500,
                              on_click=lambda _: self.page.run_task(self.toggle_record)),
                self._input_field,
                ft.IconButton(ft.Icons.SEND, icon_color=ft.Colors.BLUE_400,
                              on_click=lambda _: self.page.run_task(self.send_current)),
            ]),
        ], expand=True, spacing=6)
        self.show(body)
        self.render_messages()

    def _mic_icon(self):
        return ft.Icons.STOP_CIRCLE if self._recording else ft.Icons.MIC_NONE

    # ---------- 媒体发送 ----------
    async def pick_and_send_media(self, kind: str, _=None):
        if not self.conn or not self.current_conv:
            return
        try:
            files = self._picker.pick_files(dialog_title="选择文件" if kind == "video" else "选择图片",
                                            file_type=_file_type(kind), allow_multiple=False)
        except Exception as e:
            self.notify("选择文件失败", str(e)[:80])
            return
        if not files:
            return
        path = files[0].path
        await self._upload_and_send(kind, path)

    async def toggle_record(self, _=None):
        if not self.conn or not self.current_conv:
            return
        if not self._recording:
            try:
                ok = await self._recorder.has_permission()
                if not ok:
                    self.notify("无法录音", "未获得麦克风权限")
                    return
                self._record_path = str(
                    (tempfile.gettempdir() / ("tqchat_voice_" + uuid.uuid4().hex + ".aac")))
                started = await self._recorder.start_recording(output_path=self._record_path)
                if not started:
                    self.notify("录音失败", "录音启动失败")
                    return
                self._recording = True
                self._record_start = time.time()
                if self._record_hint:
                    self._record_hint.value = "● 录音中… 再按一次麦克风发送"
                    self._record_hint.visible = True
                # 刷新麦克风按钮图标
                self._refresh_mic()
            except Exception as e:
                self.notify("录音失败", str(e)[:80])
        else:
            try:
                out_path = await self._recorder.stop_recording()
            except Exception:
                out_path = self._record_path
            self._recording = False
            duration_ms = int((time.time() - self._record_start) * 1000)
            if self._record_hint:
                self._record_hint.visible = False
            self._refresh_mic()
            if out_path:
                await self._upload_and_send("voice", out_path, duration_ms=duration_ms)

    def _refresh_mic(self):
        # 重新渲染整个聊天页以更新麦克风图标（简单可靠）
        if self.current_conv and self._msg_list:
            self.render_messages()

    async def _upload_and_send(self, kind: str, path: str, duration_ms: int = 0):
        try:
            media = await self.api.upload_media(path, duration_ms)
        except Exception as e:
            self.notify("上传失败", str(e)[:80])
            return
        cmid = uuid.uuid4().hex
        media_full = {**media, "media_url": f"/media/{media['media_id']}"}
        label = MEDIA_PREVIEW.get(kind, kind)
        self.store.add_outgoing(self.current_conv, cmid, label, msg_type=kind, media=media_full)
        self.render_messages()
        try:
            await self.conn.send_media(self.current_conv, kind, media["media_id"],
                                       content=label, client_msg_id=cmid)
        except Exception:
            self.render_messages()

    # ---------- 消息气泡 ----------
    def _sender_name(self, sender_id: int) -> str:
        if sender_id == self.api.user_id or sender_id == -1:
            return "我"
        for u in self.contacts:
            if u["id"] == sender_id:
                return u["display_name"]
        return f"用户{sender_id}"

    def _media_control(self, m: dict) -> ft.Control | None:
        """媒体消息主体控件；非媒体返回 None。"""
        mt = m.get("msg_type", "text")
        if mt == "text" or not m.get("media_id"):
            return None
        url = self.api.media_url(m["media_id"])

        if mt == "image":
            img = ft.Image(
                src=url, width=220, fit=ft.ImageFit.CONTAIN,
                border_radius=10, error_content=ft.Text("图片加载失败", size=12),
            )
            return ft.GestureDetector(content=img, on_tap=lambda _: self._show_image(url))

        if mt == "voice":
            secs = max(1, round((m.get("media_duration_ms") or 0) / 1000))
            key = f"v:{m['msg_id'] or m.get('client_msg_id')}"
            playing = self._playing_key == key
            return ft.GestureDetector(
                content=ft.Row([
                    ft.Icon(ft.Icons.PLAY_ARROW if playing else ft.Icons.PLAY_ARROW_ROUNDED,
                            color=ft.Colors.BLUE_600),
                    ft.Text("语音", size=14),
                    ft.Text(f"{secs}\"", size=13, color=ft.Colors.GREY_500),
                ], spacing=4),
                on_tap=lambda _, k=key, u=url: self.page.run_task(self._toggle_voice, k, u),
            )

        if mt == "video":
            return ft.GestureDetector(
                content=ft.Row([
                    ft.Icon(ft.Icons.PLAY_CIRCLE_OUTLINE, color=ft.Colors.BLUE_600, size=28),
                    ft.Column([
                        ft.Text("视频", size=14),
                        ft.Text(m.get("media_filename") or "", size=11, color=ft.Colors.GREY_500),
                    ], spacing=1),
                ], spacing=6),
                on_tap=lambda _, u=url: self._show_video(u),
            )
        return None

    def _show_image(self, url: str):
        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text("图片预览"),
            content=ft.Image(src=url, fit=ft.ImageFit.CONTAIN, width=340,
                             error_content=ft.Text("加载失败")),
            actions=[ft.TextButton("关闭", on_click=lambda _: self.page.pop_dialog())],
        ))

    def _show_video(self, url: str):
        video = Video(playlist=[VideoMedia(src=url)], width=340, height=260, autoplay=True)
        self._video_ref = video
        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text("视频播放"),
            content=video,
            actions=[ft.TextButton("关闭", on_click=lambda _: self._close_video())],
        ))

    def _close_video(self):
        try:
            if self._video_ref:
                self._video_ref.pause()
        except Exception:
            pass
        self._video_ref = None
        self.page.pop_dialog()

    async def _toggle_voice(self, key: str, url: str):
        if self._playing_key == key:
            try:
                self._audio.pause()
            except Exception:
                pass
            self._playing_key = None
        else:
            try:
                self._audio.src = url
                self._audio.update()
                await self._audio.play()
                self._playing_key = key
            except Exception as e:
                self.notify("播放失败", str(e)[:60])
        self.render_messages()

    def build_bubble(self, m: dict) -> ft.Control:
        mine = (m["sender_id"] == self.api.user_id) or (m["msg_id"] is None)
        media_ctl = self._media_control(m)
        is_media = media_ctl is not None

        def text_body(bg):
            inner = ft.Column([], spacing=3)
            if self.current_is_group and not mine:
                inner.controls.append(ft.Text(self._sender_name(m["sender_id"]), size=11,
                                              color=ft.Colors.BLUE_400, weight=ft.FontWeight.BOLD))
            inner.controls.append(ft.Text(m["content"], size=15, selectable=True))
            return ft.Container(inner, bgcolor=bg, border_radius=12, padding=pad(horizontal=10, vertical=8))

        def media_body(bg):
            inner = ft.Column([], spacing=3)
            if self.current_is_group and not mine:
                inner.controls.append(ft.Text(self._sender_name(m["sender_id"]), size=11,
                                              color=ft.Colors.BLUE_400, weight=ft.FontWeight.BOLD))
            inner.controls.append(media_ctl)
            if m.get("content") and m.get("content") not in MEDIA_PREVIEW.values():
                inner.controls.append(ft.Text(m["content"], size=13))
            return ft.Container(inner, bgcolor=bg, border_radius=12, padding=pad(8, 8))

        body = media_body if is_media else text_body
        if mine:
            icon_cfg = STATUS_ICON.get(m["status"], STATUS_ICON["sending"])
            status_icon = (ft.Icon(icon_cfg[0], size=14, color=icon_cfg[1], tooltip=icon_cfg[2])
                           if icon_cfg[0] else ft.Container(width=14))
            return ft.Row([
                ft.Container(width=40),
                ft.Container(body(ft.Colors.BLUE_50), expand=True, alignment=ft.Alignment.CENTER_RIGHT),
                status_icon,
            ])
        return ft.Row([
            ft.CircleAvatar(content=ft.Text(self._sender_name(m["sender_id"])[:1]), bgcolor=ft.Colors.BLUE_100,
                            color=ft.Colors.BLUE_700, radius=16),
            ft.Container(width=6),
            body(ft.Colors.GREY_100),
        ])

    def render_messages(self):
        if not self.current_conv or not self._msg_list:
            return
        lst = self._msg_list
        lst.controls.clear()
        for m in self.store.messages(self.current_conv):
            lst.controls.append(self.build_bubble(m))
        self.page.update()
        try:
            if lst.controls:
                lst.scroll_to(offset=-1, duration=100)
        except Exception:
            pass

    async def send_current(self, _=None):
        field = self._input_field
        text = (field.value or "").strip()
        if not text or not self.conn or not self.current_conv:
            return
        field.value = ""
        field.update()
        cmid = uuid.uuid4().hex
        self.store.add_outgoing(self.current_conv, cmid, text)
        self.render_messages()
        try:
            await self.conn.send_text(self.current_conv, text, client_msg_id=cmid)
        except Exception:
            self.render_messages()

    async def back_to_contacts(self, _=None):
        self.current_conv = None
        self._msg_list = None
        try:
            self._audio.pause()
        except Exception:
            pass
        await self.refresh_and_rebuild()

    # ---------- 网络回调 ----------
    def start_connection(self):
        self.conn = Connection(load_server_url(), self.api.token, self.store)
        self.conn.on_message = self.on_message
        self.conn.on_status = self.on_status
        self.conn.on_ack = self.on_ack
        self.conn.on_conn_state = self.on_conn_state
        self.conn.on_call = self._on_call_network
        self.conn.start()

    def on_message(self, conv_key: str, data: dict):
        is_current = conv_key == self.current_conv
        if is_current:
            self.render_messages()
            if self.conn:
                asyncio.create_task(self.conn.mark_read(conv_key))
        else:
            self.store.unread[conv_key] = self.store.unread.get(conv_key, 0) + 1
            sender = self._sender_name(data.get("sender_id", 0))
            preview = data.get("content") or MEDIA_PREVIEW.get(data.get("msg_type", "text"), "[消息]")
            where = self.store.groups.get(conv_key, {}).get("name", sender)
            if self._app_visible:
                # app 在前台：应用内横幅
                self.notify(f"{where} · {sender}", preview[:40])
            else:
                # app 在后台/熄屏：系统通知栏
                asyncio.create_task(self._system_notify(f"{where} · {sender}", preview[:60], conv_key))
            # 通讯录页刷新角标
            if self._msg_list is None:
                self.show(self.contacts_view())

    # ---------- 通知与保活 ----------
    async def _setup_notifications(self):
        """登录后：初始化通知渠道、申请权限、启动前台保活服务。"""
        try:
            await self._notifier.init()
            granted = await self._notifier.request_permission()
            if not granted:
                print("[notify] notification permission not granted")
            await self._notifier.start_keepalive("TQchat", "连接保持中，消息及时送达")
        except Exception as e:
            print("[notify] setup failed:", e)

    def _on_app_lifecycle(self, e: ft.AppLifecycleStateChangeEvent):
        self._app_visible = e.state in (ft.AppLifecycleState.SHOW, ft.AppLifecycleState.RESUME)

    async def _system_notify(self, title: str, body: str, conv_key: str):
        try:
            await self._notifier.show_message(title, body, payload=conv_key)
        except Exception as e:
            print("[notify] show failed:", e)

    async def _on_notification_tap(self, e):
        payload = getattr(e, "payload", "") or ""
        if payload:
            await self._open_conv_by_key(payload)
        elif self._msg_list is None:
            self.show(self.contacts_view())

    async def _open_conv_by_key(self, conv_key: str):
        for g in self.groups:
            if g["conv_key"] == conv_key:
                await self.open_group(g)
                return
        for u in self.contacts:
            if u["id"] != self.api.user_id and conv_key == self.store.conv_key_for(self.api.user_id, u["id"]):
                await self.open_chat(u)
                return
        if self._msg_list is None:
            self.show(self.contacts_view())

    def on_ack(self, msg: dict):
        if self.current_conv:
            self.render_messages()

    def on_status(self, conv_key: str, msg_id: int, status: str):
        changed = self.store.on_status(conv_key, msg_id, status)
        if changed and conv_key == self.current_conv:
            self.render_messages()

    def on_conn_state(self, state: str):
        if not self._state_chip:
            return
        text = {"connected": "在线", "connecting": "连接中…",
                "reconnecting": "重连中…", "disconnected": "离线"}.get(state, "")
        color = ft.Colors.GREEN_400 if state == "connected" else ft.Colors.ORANGE_400
        self._state_chip.value = text
        self._state_chip.color = color
        self.page.update()

    # ---------- 通话（WebRTC） ----------
    def _on_call_network(self, data: dict):
        self.page.run_task(self._handle_call_event, data)

    async def start_call(self, media: str, _=None):
        if self.call_state or not self.conn or self.current_is_group:
            return
        call_id = uuid.uuid4().hex
        self.call_state = {
            "call_id": call_id, "role": "caller", "state": "outgoing",
            "media": media, "peer_id": self.current_peer_id, "peer_name": self.current_title,
        }
        self._show_call_view()
        await self.conn.send_call({
            "type": "call.invite", "call_id": call_id,
            "target_user_id": self.current_peer_id, "media": media,
        })

    async def accept_call(self, _=None):
        if not self.call_state:
            return
        cs = self.call_state
        cs["state"] = "active"
        if self._call_status:
            self._call_status.value = "正在接通…"
        self.page.update()
        await self.conn.send_call({"type": "call.accept", "call_id": cs["call_id"]})
        # 被叫先建好 PeerConnection 等对方 offer
        if self.call_ctrl:
            try:
                await self.call_ctrl.start(cs["media"], ICE_SERVERS)
            except Exception as e:
                await self._call_teardown(notify=f"初始化失败: {e}")

    async def reject_call(self, _=None):
        if not self.call_state:
            return
        await self.conn.send_call({"type": "call.reject", "call_id": self.call_state["call_id"], "reason": "rejected"})
        await self._call_teardown()

    async def hangup_call(self, _=None):
        if not self.call_state:
            return
        cs = self.call_state
        msg_type = "call.hangup" if cs["state"] == "active" else "call.cancel"
        await self.conn.send_call({"type": msg_type, "call_id": cs["call_id"], "reason": "hangup"})
        await self._call_teardown()

    async def _handle_call_event(self, data: dict):
        t = data.get("type")

        # 不在通话中：只关心来电
        if not self.call_state:
            if t == "call.incoming":
                self.call_state = {
                    "call_id": data["call_id"], "role": "callee", "state": "incoming",
                    "media": data.get("media", "audio"),
                    "peer_id": data.get("from_user_id"),
                    "peer_name": data.get("from_name") or f"用户{data.get('from_user_id')}",
                }
                # app 在后台：发系统来电通知（点击唤起 app 显示来电界面）
                if not self._app_visible:
                    asyncio.create_task(self._system_notify(
                        f"{self.call_state['peer_name']} 来电",
                        "语音/视频通话邀请，点击接听", "",
                    ))
                self._show_call_view()
            elif t in ("call.accepted", "call.hangup"):
                pass  # 陈旧信令，忽略
            return

        cs = self.call_state
        call_id = data.get("call_id")
        if call_id and call_id != cs["call_id"]:
            return  # 其他通话的信令

        if t == "call.ringing":
            if self._call_status:
                self._call_status.value = "正在等待对方接受…"

        elif t == "call.accepted":
            # 主叫：对方接受 → 建 WebRTC → 发 offer
            cs["state"] = "active"
            if self._call_status:
                self._call_status.value = "正在接通…"
            self.page.update()
            if self.call_ctrl:
                try:
                    await self.call_ctrl.start(cs["media"], ICE_SERVERS)
                    offer = await self.call_ctrl.create_offer()
                    await self.conn.send_call({"type": "call.sdp", "call_id": cs["call_id"], "sdp": offer})
                except Exception as e:
                    await self._call_teardown(notify=f"通话建立失败: {e}")

        elif t == "call.sdp":
            sdp = data.get("sdp") or {}
            if self.call_ctrl:
                try:
                    if sdp.get("type") == "offer":
                        # 被叫：setRemote(offer) → answer
                        await self.call_ctrl.start(cs["media"], ICE_SERVERS)
                        await self.call_ctrl.set_remote_description("offer", sdp.get("sdp", ""))
                        answer = await self.call_ctrl.create_answer()
                        await self.conn.send_call({"type": "call.sdp", "call_id": cs["call_id"], "sdp": answer})
                        cs["state"] = "active"
                        if self._call_status:
                            self._call_status.value = "正在接通…"
                        self.page.update()
                    else:
                        # 主叫：收到 answer
                        await self.call_ctrl.set_remote_description("answer", sdp.get("sdp", ""))
                except Exception as e:
                    await self._call_teardown(notify=f"协商失败: {e}")

        elif t == "call.ice":
            cand = data.get("candidate") or {}
            if self.call_ctrl:
                try:
                    await self.call_ctrl.add_ice_candidate(
                        cand.get("candidate"), cand.get("sdp_mid"), cand.get("sdp_mline_index"))
                except Exception:
                    pass

        elif t in ("call.rejected", "call.cancelled", "call.hangup", "call.busy"):
            reasons = {"call.rejected": "对方已拒绝", "call.cancelled": "对方已取消",
                       "call.hangup": "通话已结束", "call.busy": "对方正忙"}
            await self._call_teardown(notify=reasons.get(t))

        elif t == "call.error":
            reason = data.get("reason", "")
            text = {"offline": "对方不在线", "no_user": "对方不存在"}.get(reason, f"呼叫失败({reason})")
            await self._call_teardown(notify=text)

    # ---------- 通话视图 ----------
    def _show_call_view(self):
        cs = self.call_state
        media = cs["media"]
        is_video = media == "video"

        self.call_ctrl = WebRTCCall(
            show_local=is_video, show_remote=is_video,
            expand=True,
        )
        self.call_ctrl.on_ice_candidate = self._on_ice_candidate
        self.call_ctrl.on_connection_state = self._on_conn_state
        self.call_ctrl.on_remote_ready = self._on_remote_ready
        self.call_ctrl.on_error = self._on_call_error

        # 状态文案
        if cs["state"] == "outgoing":
            status = f"正在呼叫 {cs['peer_name']}…"
        elif cs["state"] == "incoming":
            status = f"{cs['peer_name']} 邀请你{'视频' if is_video else '语音'}通话"
        else:
            status = "正在接通…"
        self._call_status = ft.Text(status, size=16, color=ft.Colors.WHITE)
        self._call_timer = ft.Text("", size=14, color=ft.Colors.WHITE_70)

        name_row = ft.Row([
            ft.Icon(ft.Icons.PERSON_CIRCLE, size=72, color=ft.Colors.WHITE),
        ], alignment=ft.MainAxisAlignment.CENTER)
        title = ft.Text(cs["peer_name"], size=24, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE)

        # 按钮区
        self._mute_btn = ft.IconButton(
            icon=ft.Icons.MIC, icon_color=ft.Colors.WHITE, icon_size=30,
            bgcolor=ft.Colors.WHITE_24, tooltip="静音", visible=cs["state"] == "active",
            on_click=lambda _: self.page.run_task(self._toggle_mute),
        )
        self._cam_btn = ft.IconButton(
            icon=ft.Icons.CAMERASWITCH, icon_color=ft.Colors.WHITE, icon_size=30,
            bgcolor=ft.Colors.WHITE_24, tooltip="切换摄像头", visible=is_video and cs["state"] == "active",
            on_click=lambda _: self.page.run_task(self._switch_cam),
        )
        self._mute_on = False

        if cs["state"] == "incoming":
            bottom = ft.Row([
                ft.IconButton(icon=ft.Icons.CALL_END, icon_color=ft.Colors.WHITE, icon_size=32,
                              bgcolor=ft.Colors.RED_600, tooltip="拒绝", on_click=lambda _: self.page.run_task(self.reject_call)),
                ft.IconButton(icon=ft.Icons.CALL, icon_color=ft.Colors.WHITE, icon_size=32,
                              bgcolor=ft.Colors.GREEN_600, tooltip="接听", on_click=lambda _: self.page.run_task(self.accept_call)),
            ], alignment=ft.MainAxisAlignment.CENTER, spacing=60)
        else:
            bottom = ft.Row([
                self._mute_btn,
                self._cam_btn,
                ft.IconButton(icon=ft.Icons.CALL_END, icon_color=ft.Colors.WHITE, icon_size=32,
                              bgcolor=ft.Colors.RED_600, tooltip="挂断", on_click=lambda _: self.page.run_task(self.hangup_call)),
            ], alignment=ft.MainAxisAlignment.CENTER, spacing=40)

        top_ui = ft.Container(
            ft.Column([name_row, title, self._call_status, self._call_timer],
                      horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=6),
            padding=pad(vertical=36), alignment=ft.Alignment.TOP_CENTER,
        )
        bottom_ui = ft.Container(bottom, padding=pad(vertical=30), alignment=ft.Alignment.BOTTOM_CENTER)

        body = ft.Stack([
            ft.Container(self.call_ctrl, bgcolor=ft.Colors.BLUE_GREY_900, expand=True),
            top_ui,
            bottom_ui,
        ], expand=True)
        self.show(body)
        self._start_timer()

    def _start_timer(self):
        self._stop_timer()
        self._call_start_ts = time.time()
        self._call_timer_task = asyncio.create_task(self._timer_loop())

    def _stop_timer(self):
        if self._call_timer_task:
            self._call_timer_task.cancel()
            self._call_timer_task = None

    async def _timer_loop(self):
        try:
            while True:
                await asyncio.sleep(1)
                if self.call_state and self.call_state.get("state") == "active" and self._call_timer:
                    secs = int(time.time() - self._call_start_ts)
                    self._call_timer.value = f"{secs // 60:02d}:{secs % 60:02d}"
                    self.page.update()
        except asyncio.CancelledError:
            pass

    def _on_ice_candidate(self, e):
        if self.conn and self.call_state:
            asyncio.create_task(self.conn.send_call({
                "type": "call.ice", "call_id": self.call_state["call_id"],
                "candidate": {"candidate": e.candidate, "sdp_mid": e.sdp_mid, "sdp_mline_index": e.sdp_mline_index},
            }))

    def _on_conn_state(self, e):
        if self._call_status and e.state in ("connected", "failed", "disconnected"):
            text = {"connected": "已连接", "failed": "连接失败", "disconnected": "连接断开"}.get(e.state, "")
            self._call_status.value = text
            self.page.update()
            if e.state in ("failed", "disconnected") and self.call_state:
                self.page.run_task(self._call_teardown)

    def _on_remote_ready(self, e):
        if self._call_status:
            self._call_status.value = "通话中"
        self.page.update()

    def _on_call_error(self, e):
        self.page.run_task(self._call_teardown, f"通话错误: {e.message}")

    async def _toggle_mute(self, _=None):
        if not self.call_ctrl:
            return
        self._mute_on = not self._mute_on
        try:
            await self.call_ctrl.set_audio_enabled(not self._mute_on)
            if self._mute_btn:
                self._mute_btn.icon = ft.Icons.MIC_OFF if self._mute_on else ft.Icons.MIC
                self._mute_btn.update()
        except Exception:
            pass

    async def _switch_cam(self, _=None):
        if self.call_ctrl:
            try:
                await self.call_ctrl.switch_camera()
            except Exception:
                pass

    async def _call_teardown(self, notify: str | None = None):
        self._stop_timer()
        if self.call_ctrl:
            try:
                await self.call_ctrl.dispose()
            except Exception:
                pass
        self.call_ctrl = None
        self.call_state = None
        if notify:
            self.notify("通话", notify[:60])
        # 返回原视图
        if self.current_conv:
            await self._enter_chat()
        else:
            self.show(self.contacts_view())

    # ---------- 登出/刷新 ----------
    async def do_logout(self, _=None):
        if self.conn:
            await self.conn.stop()
            self.conn = None
        try:
            await self._notifier.stop_keepalive()
        except Exception:
            pass
        await self.api.logout()
        self.store = Store()
        self.show(self.login_view())

    async def refresh_and_rebuild(self, _=None):
        try:
            await self.refresh_data()
        except Exception as e:
            print("refresh failed:", e)
        self.show(self.contacts_view())


def main(page: ft.Page):
    app = App(page)
    app.show(app.login_view())


if __name__ == "__main__":
    ft.run(main)
