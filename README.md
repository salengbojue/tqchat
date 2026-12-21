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

## 测试

```bash
cd server
.venv\Scripts\python -m pytest tests/test_reliability.py -x -q    # 服务端端到端可靠性
.venv\Scripts\python tests/test_client_protocol.py                # 客户端协议层（需先启动 8765 服务）
```

## 目录结构

```
server/          FastAPI 服务端（app/ 源码, tests/ 测试）
client/          Flet 客户端（main.py 入口, pyproject.toml 打包配置）
deploy/          docker-compose.yml 生产编排
```

## 分阶段计划

- ✅ 阶段 1：注册管理/登录/通讯录/单聊文本/可靠性协议/离线补推/断线重连/四档状态
- ⏳ 阶段 2：图片/语音/视频消息、内嵌 Web 管理后台、前台服务推送、群聊
- ⏳ 阶段 3：WebRTC 音视频通话（flutter_webrtc 自定义控件 + 自建信令）
- ⏳ 二期：iOS 安装包
