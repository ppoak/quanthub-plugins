# 雪球数据采集

## 任务与共享模块

| 文件 | 用途 |
| --- | --- |
| `scripts/xueqiu/client.py` | 采集任务共用的账号选择、代理和请求客户端。 |
| `scripts/xueqiu/accounts.py`、`scripts/xueqiu/login.py` | 账号读取和 Token 写回、账号身份验证与浏览器二维码操作。 |
| `scripts/fetch_xueqiu_social_count.py` | 采集股票关注数与讨论数并写入日分区。 |
| `scripts/fetch_xueqiu_hot_rank.py` | 采集热榜结果并写入日分区。 |
| `scripts/fetch_xueqiu_status.py` | 构建候选股票池，采集雪球状态评论并写入日分区。 |
| `scripts/fetch_xueqiu_cube_rebalance.py` | 采集组合调仓买卖次数并写入日分区。 |
| `scripts/xueqiu_relogin.py` | 验号并通过绑定的 QQ 私聊完成扫码续登。 |


## 访问配置

在项目根目录 `.env` 中配置：

```dotenv
# phone,private_qq_openid,http_proxy_url,token
XUEQIU_ACCOUNT_0650='13800000650,PRIVATE_OPENID_A,http://127.0.0.1:18081,token_a'
XUEQIU_ACCOUNT_B='13800000002,PRIVATE_OPENID_B,,'
XUEQIU_PROXY=http://127.0.0.1:7890
```

ID 使用大写字母、数字或下划线。手机号与私聊 OpenID 必填；不同账号不可共用同一 OpenID。账号代理优先，留空时使用 `--proxy` 或全局 `XUEQIU_PROXY`，均未设置时直连。Token 可留空，扫码取得 Token 后才参与采集。只按前三个英文逗号拆分账号记录，Token 中其余逗号原样保留。

### 从旧配置迁移

将账号记录的第二字段替换为该用户在目标 QQ Bot 下的私聊 OpenID，保留原手机号、代理与 Token。若曾使用独立 OpenID 配置，核对账号 ID 后移入对应行。不要把同一 OpenID 复制给多条记录。项目中仅供旧续登通道使用的配置可以删除；其他服务共用的配置不要动。

可在 `.env` 设置采集和验号参数，例如：

```dotenv
XUEQIU_STATUS_WORKERS=2
XUEQIU_STATUS_BATCH_SIZE=20
XUEQIU_STATUS_SLEEP=1.0
XUEQIU_STATUS_RETRIES=1
XUEQIU_STATUS_MAX_PAGES=20
XUEQIU_STATUS_CANDIDATE_LIMIT=200
XUEQIU_RELOGIN_VERIFY_TIMEOUT=20
```

采集脚本默认使用业务时区的当天；热榜和社交计数读取当前快照，`--date` 不会把实时结果变成历史数据。

## 数据表

| 表 | 内容与写入键 |
| --- | --- |
| `xueqiu_social_count` | 全市场股票的关注数和讨论数；`(code, date)`。 |
| `xueqiu_hot_rank` | 热榜结果；默认类型 `12` 和 `22`。 |
| `xueqiu_status` | 每条状态的精简评论字段；`status_id`。 |
| `xueqiu_cube_rebalance` | 组合买入、卖出次数；`(code, date)`。 |

热榜的 `source_rank` 表示榜内名次，`value_increment` 表示热度增量，`rank_change` 表示名次变化。状态表保存清理 HTML 后的 `text_plain`。雪球数据以 Hive `date` 路径保存，日期从分区目录读取。组合调仓接口返回近期历史窗口，一次采集可能更新多个历史日期分区。

## 小范围采集

```sh
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_social_count.py" --date 2026-06-02 --codes 002384.SZ --data-root data --table-name xueqiu_social_count_test --workers 1 --sleep 0 --timeout 20 --retries 0
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_hot_rank.py" --date 2026-06-02 --data-root data --table-name xueqiu_hot_rank_test --timeout 20 --retries 0 --hot-size 5 --hot-rank-types 12
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_status.py" --date 2026-06-01 --codes 688008.SH --data-root data --table-name xueqiu_status_test --workers 1 --batch-size 1 --count 20 --max-pages 1 --sleep 0 --timeout 20 --retries 0
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_cube_rebalance.py" --date 2026-06-02 --codes 002384.SZ --data-root data --table-name xueqiu_cube_rebalance_test --workers 1 --sleep 0 --timeout 20 --retries 0
```

验证结束后，清理 `_test` 数据表。

## 正式运行参数

```sh
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_social_count.py" --date <YYYY-MM-DD> --data-root data --table-name xueqiu_social_count --workers 2 --sleep 0.2 --timeout 30 --retries 2 --failure-retry-rounds 1 --failure-retry-workers 1 --failure-retry-sleep 1.0 --failure-retry-timeout 30 --failure-retry-retries 3
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_hot_rank.py" --date <YYYY-MM-DD> --data-root data --table-name xueqiu_hot_rank --timeout 20 --retries 1 --hot-rank-types 12 22
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_status.py" --date <YYYY-MM-DD> --data-root data --table-name xueqiu_status --workers 1 --batch-size 10 --sleep 2 --timeout 30 --retries 2 --candidate-limit 500 --candidate-hot-limit 300 --candidate-social-limit 300 --candidate-cube-limit 200 --max-pages 50
uv run --locked python "<path-to-skill>/scripts/fetch_xueqiu_cube_rebalance.py" --date <YYYY-MM-DD> --data-root data --table-name xueqiu_cube_rebalance --workers 2 --sleep 0.2 --timeout 20 --retries 1 --failure-retry-rounds 1 --failure-retry-workers 1 --failure-retry-sleep 2.0 --failure-retry-timeout 30 --failure-retry-retries 5
```

手工示例依次从热榜、讨论数、调仓活跃度取最多 300、300、200 条，去重后最多采集 500 只，并非保证采满。单只股票翻满 50 页仍未确认到达目标日前一日或来源末页时，结果表的 `Page limit reached (coverage incomplete)` 会列出该股票代码；已采到的评论照常发布。全市场范围通过 `--full-universe` 显式开启，适合经过评估的专项任务。社交计数使用双 worker 首轮采集，失败证券再以单 worker 和较长间隔重试；成功记录先写入，仍有失败时脚本返回失败状态。组合调仓同样先快速采集，再用保守参数重试失败证券，成功记录先 upsert。

状态任务遇到已有日期分区时，确认后用 `--replace-existing` 重跑。新批次先写暂存目录，全部股票采集成功且总行数非零才发布。若进程在发布的两次重命名之间中止，下次运行会先恢复旧分区，再按替换参数处理。社交计数有证券失败，或使用 `--codes`、`--limit` 局部采集时，只按 `(code, date)` 合并成功记录；未采到的股票保留原值。

## 雪球重登录

### 它做什么

`--check-accounts` 逐账号核对手机号并获取雪球用户名。Token 缺失、被雪球拒绝或手机号不匹配时，可以通过 Chrome 二维码重登录。接口暂时不可用或掩码手机号匹配多个账号时，脚本记录失败原因并继续处理其他账号。重登录成功后，新 Token 按账号键写回项目配置，供下次运行读取。

结果输出到终端；任一账号失败时，脚本以非零状态退出。

需要扫码时，运行进程须能读取同一个 QQ Bot 的 `QQ_APP_ID` 和 `QQ_CLIENT_SECRET`，并使用该 Bot 下对应用户的私聊 OpenID。脚本直接调用 QQ 的私聊图片接口，不读取 Hermes profile，不启动消息监听，也不回退到群聊。未取得消息 ID 时停止本轮，不盲目重发。

每个账号每轮最多发送 **5 张二维码（含首张）**。脚本依据雪球页面的失效状态自动换码，不按一分钟定时重发，也没有整轮十分钟截止时间。第 5 张仍可正常扫码；如果它也失效，本轮失败并保留旧 Token，不发第 6 张。QQ 只用于收图，不需要回复、点击按钮或安装回调 hook。

### 需要哪些文件

| 文件 | 做什么 |
| --- | --- |
| `scripts/xueqiu_relogin.py` | 一次性检查全部账号或续登单个账号，按需发送二维码并保存 Token。 |
| `.env` | 保存手机号、私聊 OpenID、代理和 Token。不要提交到 Git。 |
| `.tmp/database-maintenance/xueqiu-auth/browser` | 保存每个账号的 Chrome 登录状态。不要提交到 Git。 |

每个手机号都有独立的 Chrome 登录状态目录。如果已有会话有效且手机号正确，不需要再次扫码。



### 手动登录

在项目根目录运行：

```sh
uv run --locked python "<path-to-skill>/scripts/xueqiu_relogin.py" --account 0650 --env-path .env
```

然后：

1. 在绑定的 QQ 私聊中查看二维码。
2. 用雪球 App 扫码并确认；同一部手机上可以先保存图片，再从相册识别。
3. 如已过期，等待 QQ 收到新图并扫最新一张。不打算登录时，忽略即可。

程序核对登录后的手机号，再在写入锁内复核账号记录。通过后只更新该账号行的 Token，并保留文件权限。

### 一次性检查全部账号

```sh
uv run --locked python "<path-to-skill>/scripts/xueqiu_relogin.py" --check-accounts
```

单账号续登可使用 `--account <ID>` 或已登记的完整手机号。`XUEQIU_RELOGIN_VERIFY_TIMEOUT` 控制单次验号请求，不限制扫码等待的总时长。

## 故障处理

- HTTP 405 按可能的 WAF 限制排查；先降低并发、增加请求间隔，再确认 Token 和该账号使用的代理连通性。
- 状态任务重跑时重新采集，不续写中断的批次。
