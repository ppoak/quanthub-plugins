# 雪球 QQ 续登

雪球续登只使用 QQ 私聊。账号必须绑定 OpenID；需要扫码时，脚本通过本机 Gateway 发送二维码并接收刷新或取消操作。

## 安全约束

- 每次续登创建随机 `run_id`，刷新和取消回调只绑定该 run，不使用进程级共享回调。
- 账号记录的第二个字段是私聊 OpenID，一个 OpenID 只绑定一个雪球账号。按钮只能由绑定用户触发。
- 回调必须来自 QQ 私聊（`qqbot:c2c`），并携带同一个 Hermes session key。群聊、频道、其他用户和其他 session 一律拒绝。
- run 到达固定 deadline 后立即失效；刷新只换二维码，不重算或延长 deadline。旧按钮被忽略。
- 取消只结束等待并保留旧 Token；只有扫码身份验证成功且未取消时才调用 `replace_account_token`。

## 配置

在项目 `.env` 中为账号绑定 QQ OpenID：

```dotenv
XUEQIU_ACCOUNT_0650='13800000650,PRIVATE_OPENID_A,,'
XUEQIU_RELOGIN_TIMEOUT=600
```

四个字段依次是雪球手机号、QQ 私聊 OpenID、可选 HTTP 代理和雪球 Token。不要用 QQ 昵称或 QQ 数字号代替 OpenID。真实账号记录不提交到 Git。

## Hermes QQ 适配边界

已安装 Hermes 0.23.5 的 QQ adapter 实际提供了：

- `QQAdapter.set_interaction_callback(callback)` 接收已 ACK 的 `INTERACTION_CREATE`；
- `QQAdapter.send_with_keyboard(...)` 发送原生按钮卡片，按钮 action `type=1`；
- `QQAdapter.send_image(...)` / `send_image_file(...)` 发送原生二维码；
- `InteractionEvent` 提供 `scene`、`operator_openid`、`button_data`。

本工作树新增 `xueqiu/qq_transport.py`（CLI 同步 client）和 `xueqiu/qq_gateway.py`（Gateway bridge）。CLI 通过 `connect_channel(openid)` 连接当前 profile 的 `XUEQIU_QQ_SOCKET`，默认 `$HERMES_HOME/xueqiu/xueqiu-qq-gateway.sock`。socket 为当前 OS 用户、权限 0600 的 AF_UNIX；每个 run 另有随机 HMAC secret。QQ 原生按钮只在 `c2c`、绑定 OpenID、已登记 run 且签名正确时转发给 CLI；格式错误、未知、过期、群聊、其他用户或连接不可用时不调用普通 callback/model。非本前缀的原生按钮仍交给原 adapter callback。

在目标 profile 安装工作树内附带的启动 hook。以下命令从本 Skill 根目录执行，目标目录必须尚不存在；升级已有安装时先核对版本，不直接覆盖：

```sh
set -eu
hooks="${HERMES_HOME:-$HOME/.hermes}/hooks"
dest="$hooks/xueqiu-qq-bridge"
mkdir -p "$hooks"
mkdir -m 700 "$dest"
install -m 600 scripts/xueqiu/qq_hook/HOOK.yaml scripts/xueqiu/qq_hook/handler.py scripts/xueqiu/qq_gateway.py scripts/xueqiu/qq_transport.py "$dest/"
```

由运维人员从独立终端重启对应 Gateway 后生效。hook 复用已经连接的 QQ adapter，不另开 QQ 连接。`send_qr` 发送本地 PNG，二维码过期后发送原生回调按钮，不把点击当作聊天输入。QQ 凭据仍由 Hermes profile 管理；雪球 Token 只留在项目 `.env`。

连接失败时，脚本直接报错，不把二维码转发给其他收件人。

## 离线验证

不启动 Chrome 或连接 QQ、雪球服务，也可离线验证控制器：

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

这只验证授权状态机和回调边界，不能代替真实 QQ 卡片的投递与点击验收。
