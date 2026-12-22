# TQchat — 类微信即时通讯（纯 Python 全栈）

客户端 Flet（可打包 Android APK / iOS IPA），服务端 FastAPI + MySQL/SQLite + Redis。

## 快速开始（本机开发，零外部依赖）

服务端默认使用 SQLite + 进程内 KV，无需安装 MySQL/Redis：

```bash
cd server
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m app.seed        # 初始化：admin/admin123 + alice/bob/charlie(密码 123456)
.venv\Scripts\python -m app             # 启动 http://127.0.0.1:8000  (接口文档 /docs)
```

客户端（桌面调试）：

```bash
cd client
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python main.py            # 登录页里服务器地址填 http://127.0.0.1:8000
```

两台设备互聊：客户端登录不同账号（如 alice / bob），点击通讯录对方头像进入聊天。

## 生产部署（MySQL + Redis）

```bash
cd deploy
# 先修改 docker-compose.yml 中的密码/JWT_SECRET
docker compose up -d
```

客户端登录页将服务器地址改为 `http://<服务器IP>:8000`（正式使用建议加 HTTPS 反向代理）。

## 构建 Android APK

前置：安装 Flutter SDK 3.16+ 与 Android SDK（`flutter doctor` 全绿），路径加入 PATH。

```bash
cd client
flet build apk
# 产物在 build/apk/ ，安装到手机后修改登录页服务器地址即可
```

## iOS（二期）

IPA 必须 macOS + Xcode 构建（Apple 限制，Windows 无法绕过）。
可选路径：GitHub Actions macOS runner 云构建 + Apple 开发者账号签名。

## 消息可靠性设计（不丢不重）

| 机制 | 实现 |
|---|---|
| 不重 | 客户端生成 `client_msg_id`(UUID)，服务端 `(conversation_id, client_msg_id)` 唯一索引，重发幂等返回原 ack |
| 有序 | 服务端为每个会话维护递增 `seq`（事务内原子递增） |
| 不丢 | 每条消息必落库；客户端连接/重连后上报本地 `last_seq`，服务端补推 `seq > last_seq` 的消息（单一事实来源，幂等） |
| 状态四档 | 发送中 → `msg.ack` 已发送 → `msg.delivered` 已送达 → `msg.read` 已读 |
| 断线重连 | WebSocket 心跳 25s + 服务端 60s 空闲踢除 + 客户端指数退避自动重连（1→30s） |

## 内嵌 Web 管理后台

浏览器访问 `http://<服务器IP>:8000/admin/ui`，用管理员账号（admin/admin123）登录：

- 创建用户（注册入口，支持角色）
- 禁用 / 启用账号（禁用后该用户连接会被拒绝）
- 重置密码
- 查看每个用户的在线/离线状态

## 阶段 2 功能：媒体消息与群聊

- **图片消息**：聊天页点图片图标选择 → 自动上传（≤50MB，校验 MIME）→ 气泡内展示，点开大图预览
- **语音消息**：点麦克风开始录音，再点一次发送（AAC 编码，气泡显示时长，点击播放）
- **视频消息**：选择视频上传，气泡点击弹出播放器
- **群聊**：通讯录页点"发起群聊"，选人建群；群消息按成员逐个回执聚合（全部成员确认送达才算"已送达"）
- **媒体消息同样走可靠性协议**（client_msg_id 去重 + seq 离线补推）
- **新消息通知**：前台 SnackBar 横幅（非当前会话），通讯录未读角标

## 阶段 3 功能：音视频通话（WebRTC）

- 单聊内点击 📞（语音）或 📹（视频）发起通话；来电全屏振铃页可接听/拒接
- 信令走主 WebSocket：`call.invite/accept/reject/cancel/hangup` + SDP/ICE 中继（`server/app/calls.py`）
- 忙线检测（已在通话中收到新呼叫自动返回 busy）、振铃 45s 超时、通话中掉线自动挂断通知对端
- 媒体引擎为自建 Flet 扩展 `client/webrtc_ext/`（Python 控件 + Dart 桥接 `flutter_webrtc`）：
  通话中支持静音、切换前后摄像头；视频通话本地画中画 + 远端全屏
- NAT 打洞：默认公共 STUN；严格 NAT 环境可部署 coturn（见 `deploy/coturn.md`，客户端读 `TQCHAT_TURN` 环境变量）

## 测试

```bash
cd server
.venv\Scripts\python -m pytest tests/test_reliability.py -q    # 阶段1：单聊可靠性
.venv\Scripts\python -m pytest tests/test_phase2.py -q         # 阶段2：媒体/群聊/回执聚合
.venv\Scripts\python tests/test_call_signaling.py              # 阶段3：通话信令端到端
.venv\Scripts\python tests/test_client_protocol.py             # 客户端协议层
.venv\Scripts\python tests/test_client_phase2.py               # 客户端阶段2协议层
.venv\Scripts\python tests/test_client_phase3.py               # 客户端阶段3通话信令层
```

## 目录结构

```
server/          FastAPI 服务端（app/ 源码, app/calls.py 通话信令, app/static/admin.html 管理页, tests/ 测试）
client/          Flet 客户端（main.py 入口, webrtc_ext/ 自建 WebRTC 扩展, pyproject.toml 打包配置）
deploy/          docker-compose.yml 生产编排, coturn.md TURN 部署文档
```

## 分阶段计划

- ✅ 阶段 1：注册管理/登录/通讯录/单聊文本/可靠性协议/离线补推/断线重连/四档状态
- ✅ 阶段 2：图片/语音/视频消息、内嵌 Web 管理后台、群聊、前台通知横幅
- ✅ 阶段 3：WebRTC 音视频通话（自建 flet 扩展 + flutter_webrtc + 自建信令 + 忙线/超时/掉线处理）
- ⏳ 二期：iOS 安装包；Android 后台常驻通知（前台服务）；群聊通话
