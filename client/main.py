"""TQchat Flet 客户端入口。

运行: flet run client  或  python main.py
打包: flet build apk
"""
import asyncio
import uuid

import flet as ft

from api import Api
from config import load_server_url, save_server_url
from connection import Connection
from store import Store

# 消息状态 → (图标, 颜色, 提示)
STATUS_ICON = {
    "sending": (ft.Icons.SCHEDULE, ft.Colors.GREY_400, "发送中"),
    "sent": (ft.Icons.DONE, ft.Colors.GREY_400, "已发送"),
    "delivered": (ft.Icons.DONE_ALL, ft.Colors.GREY_400, "已送达"),
    "read": (ft.Icons.DONE_ALL, ft.Colors.BLUE_400, "已读"),
    "received": (None, None, ""),
}


class App:
    def __init__(self, page: ft.Page):
        self.page = page
        self.api = Api()
        self.store = Store()
        self.conn: Connection | None = None
        self.current_conv: str | None = None
        self.current_peer: dict | None = None
        self.contacts: list[dict] = []
        self._input_field: ft.TextField | None = None
        self._state_chip: ft.Text | None = None

        page.title = "TQchat"
        page.theme_mode = ft.ThemeMode.LIGHT
        page.window.width = 420
        page.window.height = 760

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
            self.page.go("/contacts")

        def on_submit(_):
            self.page.run_task(do_login)

        password.on_submit = on_submit

        return ft.View(
            "/login",
            [
                ft.Container(height=60),
                ft.Icon(ft.Icons.CHAT_BUBBLE_OUTLINE, size=64, color=ft.Colors.BLUE_400),
                ft.Text("TQchat", size=28, weight=ft.FontWeight.BOLD),
                ft.Container(height=30),
                ft.Container(server, padding=ft.symmetric(horizontal=30)),
                ft.Container(username, padding=ft.symmetric(horizontal=30)),
                ft.Container(password, padding=ft.symmetric(horizontal=30)),
                ft.Container(
                    ft.FilledButton("登 录", width=360, height=44, on_click=do_login),
                    padding=ft.symmetric(horizontal=30, vertical=10),
                ),
                error,
            ],
            horizontal_alignment=ft.MainAxisAlignment.CENTER,
        )

    # ---------- 通讯录 ----------
    async def refresh_contacts(self):
        self.contacts = await self.api.contacts()

    def contacts_view(self):
        header = ft.Row([
            ft.Text(self.api.display_name or self.api.username, size=18, weight=ft.FontWeight.BOLD, expand=True),
            ft.IconButton(ft.Icons.REFRESH, tooltip="刷新", on_click=lambda _: self.page.run_task(self.refresh_and_rebuild)),
            ft.IconButton(ft.Icons.LOGOUT, tooltip="退出登录", on_click=lambda _: self.page.run_task(self.do_logout)),
        ])

        def build_tile(u: dict):
            online = u.get("online", False)
            unread = self.store.unread.get(self.store.conv_key_for(self.api.user_id, u["id"]), 0)
            badge = ft.Container(
                ft.Text(str(unread), size=11, color=ft.Colors.WHITE),
                bgcolor=ft.Colors.RED_400, border_radius=10,
                padding=ft.symmetric(horizontal=6, vertical=1),
                visible=unread > 0,
            )
            return ft.ListTile(
                leading=ft.CircleAvatar(content=ft.Text(u["display_name"][:1]), bgcolor=ft.Colors.BLUE_100,
                                        color=ft.Colors.BLUE_700),
                title=ft.Row([
                    ft.Text(u["display_name"] + ("（我）" if u["id"] == self.api.user_id else ""), expand=True),
                    badge,
                    ft.Container(width=8, height=8, border_radius=4,
                                 bgcolor=ft.Colors.GREEN_400 if online else ft.Colors.GREY_300),
                ]),
                subtitle=ft.Text(u["username"], size=12, color=ft.Colors.GREY_500),
                on_click=lambda _, uu=u: self.page.run_task(self.open_chat, uu),
            )

        items = [header, ft.Divider(height=1)]
        for u in sorted(self.contacts, key=lambda x: x["username"]):
            items.append(build_tile(u))

        return ft.View("/contacts", [ft.Column(items, scroll=ft.ScrollMode.AUTO, expand=True)], padding=10)

    async def do_logout(self, _=None):
        if self.conn:
            await self.conn.stop()
            self.conn = None
        await self.api.logout()
        self.store = Store()
        self.page.go("/login")

    async def refresh_and_rebuild(self, _=None):
        try:
            await self.refresh_contacts()
        except Exception:
            pass
        self.page.views.clear()
        self.page.views.append(self.contacts_view())
        self.page.update()

    # ---------- 聊天页 ----------
    async def open_chat(self, peer: dict):
        self.current_peer = peer
        self.current_conv = self.store.conv_key_for(self.api.user_id, peer["id"])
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
        self.page.views.clear()
        self.page.views.append(self.contacts_view())
        self.page.views.append(self.chat_view())
        self.page.update()
        self.render_messages()

    def chat_view(self):
        state_chip = ft.Text("", size=12, color=ft.Colors.GREY_500)
        self._state_chip = state_chip

        input_field = ft.TextField(
            hint_text="输入消息…", expand=True, border_radius=20,
            on_submit=lambda _: self.page.run_task(self.send_current),
        )
        self._input_field = input_field

        return ft.View(
            f"/chat/{self.current_peer['id']}",
            [
                ft.Row([
                    ft.IconButton(ft.Icons.ARROW_BACK, on_click=lambda _: self.page.run_task(self.back_to_contacts)),
                    ft.Text(self.current_peer["display_name"], size=18, weight=ft.FontWeight.BOLD, expand=True),
                    state_chip,
                ]),
                ft.Container(height=4),
                ft.ListView(expand=True, spacing=8, padding=10),
                ft.Row([
                    input_field,
                    ft.IconButton(ft.Icons.SEND, icon_color=ft.Colors.BLUE_400,
                                  on_click=lambda _: self.page.run_task(self.send_current)),
                ]),
            ],
            padding=10,
        )

    def msg_list(self) -> ft.ListView:
        return self.page.views[-1].controls[2]

    def build_bubble(self, m: dict) -> ft.Control:
        mine = (m["sender_id"] == self.api.user_id) or (m["msg_id"] is None)
        if mine:
            icon_cfg = STATUS_ICON.get(m["status"], STATUS_ICON["sending"])
            status_icon = (ft.Icon(icon_cfg[0], size=14, color=icon_cfg[1], tooltip=icon_cfg[2])
                           if icon_cfg[0] else ft.Container(width=14))
            return ft.Row([
                ft.Container(width=40),
                ft.Container(
                    ft.Container(ft.Text(m["content"], size=15, selectable=True),
                                 bgcolor=ft.Colors.BLUE_50, border_radius=12, padding=10),
                    expand=True,
                    alignment=ft.alignment.center_right,
                ),
                status_icon,
            ])
        name = (self.current_peer["display_name"] if self.current_peer else "?")
        return ft.Row([
            ft.CircleAvatar(content=ft.Text(name[:1]), bgcolor=ft.Colors.BLUE_100, color=ft.Colors.BLUE_700, radius=16),
            ft.Container(width=6),
            ft.Container(
                ft.Container(ft.Text(m["content"], size=15, selectable=True),
                             bgcolor=ft.Colors.GREY_100, border_radius=12, padding=10),
            ),
        ])

    def render_messages(self):
        if not self.current_conv or not self.page.views:
            return
        try:
            lst = self.msg_list()
        except (IndexError, AttributeError):
            return
        lst.controls.clear()
        for m in self.store.messages(self.current_conv):
            lst.controls.append(self.build_bubble(m))
        self.page.update()
        # 滚动到底部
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
            self.render_messages()  # 连接失败，重连后由服务端兜底（未 ack 的消息其实未入库，需重发；MVP 保持简单）

    async def back_to_contacts(self, _=None):
        self.current_conv = None
        self.current_peer = None
        await self.refresh_and_rebuild()

    # ---------- 网络回调（连接任务异步上下文） ----------
    def start_connection(self):
        self.conn = Connection(load_server_url(), self.api.token, self.store)
        self.conn.on_message = self.on_message
        self.conn.on_status = self.on_status
        self.conn.on_ack = self.on_ack
        self.conn.on_conn_state = self.on_conn_state
        self.conn.start()

    def on_message(self, conv_key: str, data: dict):
        is_current = conv_key == self.current_conv
        if not is_current:
            self.store.unread[conv_key] = self.store.unread.get(conv_key, 0) + 1
        # 通讯录页需要刷新未读角标
        if self.page.views and getattr(self.page.views[0], "route", "") == "/contacts":
            self.page.views.clear()
            self.page.views.append(self.contacts_view())
            self.page.update()
        if is_current:
            self.render_messages()
            if self.conn:
                asyncio.create_task(self.conn.mark_read(conv_key))

    def on_ack(self, msg: dict):
        """发送回执：发送中 → 已发送。"""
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


def main(page: ft.Page):
    app = App(page)

    def route_change(_):
        page.views.clear()
        if not app.api.token:
            page.views.append(app.login_view())
        elif page.route == "/contacts":
            page.views.append(app.contacts_view())
        page.update()

    def view_pop(_):
        page.run_task(app.back_to_contacts)

    page.on_route_change = route_change
    page.on_view_pop = view_pop
    page.go("/login")


if __name__ == "__main__":
    ft.app(main)
