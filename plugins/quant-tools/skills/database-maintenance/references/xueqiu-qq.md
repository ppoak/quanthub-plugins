# 雪球 QQ 续登

命令行入口默认仍使用邮件。插件提供 QQ 私聊刷新和取消的控制逻辑，但单独配置 OpenID 不会启用 QQ；部署方还需要在 Gateway 侧接入适配器。本文说明该接口及其授权边界。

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

当前 Hermes QQ 适配器公开了以下可复用能力：

- `QQAdapter.set_interaction_callback(callback)` 接收 `INTERACTION_CREATE`；
- `QQAdapter.send_with_keyboard(...)` 发送按钮卡片；
- `QQAdapter.send_image_file(...)` 发送二维码图片；
- `InteractionEvent` 提供 `scene`、`operator_openid`、`button_data` 等字段。

但通用 Hermes 插件上下文没有公开“取得现有 QQAdapter 实例并绑定回调”的 hook。插件不能通过 `register_hook`、`post_message` 或私有全局变量伪造这个连接，否则会绕过平台权限和卸载生命周期。因此本仓库提供的是 adapter-neutral 的 `xueqiu.qq_relogin.QQReloginController` 和 `QQReloginChannel` 边界；部署方需要在 Hermes QQ 适配器所属的受支持集成层显式实现 `bind_controller`、`send_qr` 和 `send_controls`。没有这层公开接线时，脚本继续使用邮件二维码和 `刷新` 回复，不会假装 QQ 已启用。

接线时使用 `QQReloginInteractionBridge`，把 QQ adapter 事件转换为 `QQReloginEvent`。`session_key_for_event` 必须读取适配器为该真实事件计算的 session key，不能直接填入 run 的 key 作为“校验”：

```python
bridge = QQReloginInteractionBridge(
    controller,
    session_key_for_event=adapter_session_key_for_event,
)
# Route only this integration's button events to the bridge.
await bridge(event)
```

不要把 controller 放入全局单例；不要只校验按钮文字；不要接受群聊或没有 session key 的事件。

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
