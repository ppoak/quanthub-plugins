# 雪球 QQ 续登

为账号配置 QQ OpenID 后，命令行入口和外部调度入口会通过 Gateway 侧的 `xueqiu.qq_transport.connect_channel(openid)` 使用 QQ 私聊发送二维码，并接收刷新和取消控制；未配置绑定的账号继续使用邮件。本文说明该接口及其授权边界。

## 安全约束

- 每次续登创建随机 `run_id`，刷新和取消回调只绑定该 run，不使用进程级共享回调。
- `XUEQIU_QQ_OPENID_<ACCOUNT_ID>` 是账号绑定的私聊 OpenID；按钮只能由这个 OpenID 触发。
- 回调必须来自 QQ 私聊（`qqbot:c2c`），并携带同一个 Hermes session key。群聊、频道、其他用户和其他 session 一律拒绝。
- run 到达固定 deadline 后立即失效；刷新只换二维码，不重算或延长 deadline。旧按钮被忽略。
- 取消只结束等待并保留旧 Token；只有扫码身份验证成功且未取消时才调用 `replace_account_token`。

## 配置

在项目 `.env` 中为账号绑定 QQ OpenID：

```dotenv
XUEQIU_QQ_OPENID_0650=<绑定该账号的 QQ 私聊 OpenID>
XUEQIU_RELOGIN_TIMEOUT=600
```

OpenID 不写入 Git，也不要把它当成 QQ 昵称或 QQ 数字号。账号仍保留原来的手机号、二维码邮箱和 Token 字段，邮件刷新流程可以继续使用。

## Hermes QQ 适配边界

已安装 Hermes 0.23.5 的 QQ adapter 实际提供了：

- `QQAdapter.set_interaction_callback(callback)` 接收已 ACK 的 `INTERACTION_CREATE`；
- `QQAdapter.send_with_keyboard(...)` 发送原生按钮卡片，按钮 action `type=1`；
- `QQAdapter.send_image(...)` / `send_image_file(...)` 发送原生二维码；
- `InteractionEvent` 提供 `scene`、`operator_openid`、`button_data`。

本工作树新增 `xueqiu/qq_transport.py`（CLI 同步 client）和 `xueqiu/qq_gateway.py`（Gateway bridge）。CLI 通过 `connect_channel(openid)` 连接当前 profile 的 `XUEQIU_QQ_SOCKET`，默认 `$HERMES_HOME/xueqiu/xueqiu-qq-gateway.sock`。socket 为当前 OS 用户、权限 0600 的 AF_UNIX；每个 run 另有随机 HMAC secret。QQ 原生按钮只在 `c2c`、绑定 OpenID、已登记 run 且签名正确时转发给 CLI；格式错误、未知、过期、群聊、其他用户或连接不可用时不调用普通 callback/model。非本前缀的原生按钮仍交给原 adapter callback。

激活需要在 Gateway 的 QQ 平台插件中显式接线，不能仅靠项目插件目录自动替换已安装平台：

```python
from xueqiu.qq_gateway import install_xueqiu_gateway

bridge = install_xueqiu_gateway(adapter)
await bridge.start()          # adapter.connect() 后、开始接收事件前
# ... gateway shutdown:
await bridge.close()
```

若部署环境要求平台工厂替换，使用同一 `QQAdapter` 实例并调用上述 bridge；不要编辑 Hermes 安装目录。`send_qr` 发送本地 PNG 的原生图片消息，过期后 `send_controls` 发送 `type=1` callback keyboard，不把按钮当作聊天输入。QQ App ID、Client Secret 仍由 Hermes profile 配置管理；雪球 Token 只留在项目 `.env`。

通用 Hermes 插件上下文不应通过 `register_hook`、`post_message` 或私有全局变量伪造连接。绑定已配置但 socket 连接失败时，脚本直接失败，不降级为邮件，避免二维码发给错误通道。

## 离线验证

不启动 Chrome、QQ Gateway、SMTP、IMAP 或雪球接口时，可直接验证控制器：

```sh
PYTHONPATH="<path-to-skill>/scripts" python - <<'PY'
import asyncio
from xueqiu.qq_relogin import QQReloginController, QQReloginEvent, QQReloginRejected

now = 100.0
seen = []
controller = QQReloginController(clock=lambda: now)
run = controller.start(
    account_id="0650", bound_openid="openid-a", session_key="agent:main:qqbot:c2c:openid-a",
    deadline=200, refresh=lambda: seen.append("refresh"), cancel=lambda: seen.append("cancel"),
    run_id="run-1",
)
asyncio.run(controller.handle(QQReloginEvent(
    "qqbot:c2c", "openid-a", run.session_key, controller.button_data("run-1", "refresh")
)))
assert seen == ["refresh"]
try:
    asyncio.run(controller.handle(QQReloginEvent(
        "qqbot:group", "openid-a", run.session_key, controller.button_data("run-1", "cancel")
    )))
except QQReloginRejected:
    pass
else:
    raise AssertionError("group callback was accepted")
asyncio.run(controller.handle(QQReloginEvent(
    "qqbot:c2c", "openid-a", run.session_key, controller.button_data("run-1", "cancel")
)))
assert seen == ["refresh", "cancel"]
assert controller.active_run_ids() == ()
PY
```

这只验证授权状态机和回调边界；真实浏览器、QQ API、邮件服务和 Token 写回仍需在用户自己的环境中单独验证。
