# TQchat 项目长期记忆

## 项目定位
类微信即时通讯，纯 Python 全栈，最终产出 iOS/Android 可安装包。约 100 人使用。

## 已确认的技术决策（2026-12-21 grill-me 会话）
- **客户端**：Flet（Python UI → Flutter 打包），音视频通话用 flutter_webrtc 自定义控件封装
- **音视频**：WebRTC P2P + 自建信令（复用主 WebSocket），公共 STUN + coturn TURN 备胎
- **服务端**：单体 FastAPI（REST + WebSocket）+ MySQL + Redis；SQLAlchemy ORM
- **消息可靠性**：client_msg_id(UUID) 去重 + 会话内 seq 排序；ACK 链四档状态（发送中/已发送/已送达/已读）；离线按 seq 补推；心跳+指数退避重连
- **管理后台**：FastAPI + Jinja2 内嵌 Web 管理页
- **推送**：Android 前台服务保活 WebSocket + 本地通知（无 FCM/厂商推送）
- **iOS**：一期不做（用户无 Mac/Apple 账号，Windows 无法构建 IPA），二期可走 GitHub Actions 云构建
- **用户注册**：仅管理员生成，所有用户即通讯录

## 参考项目
- ChatWave (github.com/lifufkd/ChatWave)：FastAPI 媒体消息 API 设计参考
- HONG-LOU/socket-chat：FastAPI+WS 聊天结构参考
- OpenIM：协议概念参考（Go，不直接采用）
- flet-dev/flet、flutter-webrtc/flutter-webrtc

## 部署假设
一台 Linux 云服务器（用户未明确，Docker Compose 部署），Android 一期交付 APK。
