# coturn 部署（TURN 中继，可选）

WebRTC 打洞失败时（双方都在对称 NAT 后面），需要 TURN 服务器中继媒体流。
局域网/简单网络环境通常不需要；部署到公网且部分用户在严格 NAT 下时建议部署。

## Docker 部署（推荐）

```bash
docker run -d --name coturn \
  --network host \
  coturn/coturn \
  -n --realm=tqchat --listening-port=3478 \
  --min-port=49160 --max-port=49200 \
  --user=tqchat:tqchat123 --lt-cred-mech --no-cli
```

- `3478/udp+tcp`：STUN/TURN 端口
- `49160-49200/udp`：媒体中继端口段
- 云服务器记得在安全组放行以上端口

## 客户端配置

客户端通过环境变量读取（打包前设置或后续版本内置配置界面）：

```
TQCHAT_TURN=公网IP:3478@tqchat:tqchat123
```

## 验证

```bash
# 用 trickle-ice 在线工具测试，或：
turnutils_uclient -u tqchat -w tqchat123 -p 3478 公网IP
```

客户端 config.py 中 `ICE_SERVERS` 会自动把该 TURN 追加到 STUN 之后：
打洞成功走 P2P（低延迟），失败自动回落 TURN 中继（保证可用）。
