---
name: database-maintenance
description: 使用一次性脚本采集、写入和备份量化研究数据。
---

# 数据库维护

本 Skill 提供上游行情、财务、行业和社交数据的采集、规范化、分区写入与备份。每个脚本独立运行一次后退出，不在插件内配置或启动定时任务。

`<path-to-skill>` 指本 Skill 的安装目录。复用项目已有的 Python 3.12+ 环境；缺少所需库时，在已有 uv 项目目录安装：

```sh
uv add -r "<path-to-skill>/requirements/base.txt"
```

只安装所用来源的额外依赖：

```sh
uv add -r "<path-to-skill>/requirements/ricequant.txt"
uv add -r "<path-to-skill>/requirements/backup.txt"
```

两条命令分别用于 RiceQuant 和 Hugging Face 备份。RiceQuant 还需本机 Chrome、账号和服务器 notebook。无需重新下载插件或创建环境。

从[配置示例](assets/.env.example)将所需项补充到目标项目的 `.env`。原有凭据、数据路径和来源采集参数继续使用；运行时间、星期和任务启用列表不再由本 Skill 读取。

## 参考资料

- 数据表字段、分区和写入契约：[数据表目录](references/data-catalog.md)
- RiceQuant 下载与本地导入：[RiceQuant 采集说明](references/ricequant.md)
- 雪球身份凭据、代理、热度和组合数据：[雪球采集说明](references/xueqiu.md)
- EastMoney 个股情绪与盘中异动：[EastMoney 采集说明](references/eastmoney.md)
- Hugging Face Storage Bucket 备份与恢复：[备份说明](references/huggingface.md)

## 代码分工

- **任务脚本（`scripts/` 根目录）**：定义任务参数、选取采集范围、组织请求、清洗成目标表，并决定分区和更新策略。
- **数据源子目录**：提供可复用的来源能力，不放完整的部署机任务。例如，东财两项任务共用客户端、请求身份和代理配置；雪球任务共用账号、请求客户端及验号能力。RiceQuant 的研究服务器端导出仍在 `scripts/ricequant/client.py`，不作为部署机入口。
- **`scripts/common/`**：提供项目配置、证券代码与 `quotes_day` 股票池读取、Parquet 存储操作，不依赖任何数据源或任务脚本。以东财为例，两项任务共用分区写入机制，各自在任务脚本中定义主键及合并规则。

## 一次性运行入口

从目标项目根目录使用项目 Python 运行下表任一脚本。例如：

```sh
uv run --locked python "<path-to-skill>/scripts/fetch_ricequant.py"
```

也可先 `cd` 到目标项目，再用虚拟环境中的 Python 运行。脚本以进程当前工作目录为项目根目录，默认从中读取 `.env`，相对路径也以此为基准。命令行参数优先于对应环境变量，进程环境变量优先于 `.env`；EastMoney、雪球采集和备份的数据目录按 `--data-root`、来源专用目录、`DATA`、默认 `data` 的顺序选取。RiceQuant 依次读取 `DATASET_PATH`、`DATA`、默认 `data`。

| 原任务 | 直接执行的脚本及必要参数 |
| --- | --- |
| `eastmoney_intraday_changes` | `scripts/fetch_eastmoney_intraday_changes.py` |
| `eastmoney_stock_sentiment` | `scripts/fetch_eastmoney_stock_sentiment.py` |
| `ricequant` | `scripts/fetch_ricequant.py` |
| `xueqiu_cube_rebalance` | `scripts/fetch_xueqiu_cube_rebalance.py` |
| `xueqiu_social_count` | `scripts/fetch_xueqiu_social_count.py` |
| `xueqiu_hot_rank` | `scripts/fetch_xueqiu_hot_rank.py` |
| `xueqiu_status` | `scripts/fetch_xueqiu_status.py` |
| `xueqiu_relogin` | `scripts/xueqiu_relogin.py --check-accounts` |
| `huggingface_backup` | `scripts/sync_huggingface_bucket.py` |

六个 EastMoney 和雪球采集脚本省略 `--date` 时，使用 `DATABASE_MAINTENANCE_TIMEZONE`（默认 `Asia/Shanghai`）下的启动日。调度时应固定计划业务日，检查和采集都传同一个 `--date YYYY-MM-DD`，重试时不按当前时间重算。只有来源能返回并核实目标日的数据才可跨日补采；对实时异动、热榜等快照，错过采集窗口应报告漏跑，不把当前快照写入历史分区。RiceQuant 不接受 `--date`，须核对导出包的实际日期。

## Hermes 调度迁移

- 在部署机上为目标 profile 准备启动脚本，再由 Hermes 用 `--no-agent --script` 启动，见[启动脚本与调度示例](references/hermes-deployment.md)。运行时间、交易日检查、任务先后、整项重跑、日志收集和结果投递由外部编排负责。
- 在东财盘中异动、雪球组合调仓和 RiceQuant 前，用项目 Python 执行 `scripts/check_trading_day.py --date YYYY-MM-DD`。它读取本地安装的上交所（XSHG）日历：退出码 `0` 才继续，`1` 表示休市，正常跳过；`2` 表示参数错误、依赖缺失或日历不可用，停止并报错。覆盖期外应更新日历依赖，不得按周一至周五猜测。
- 依赖 `quotes_day` 的任务要等对应数据可用；雪球状态依赖热榜、讨论数和调仓候选，备份应在本批次入库完成后运行。
- 以进程退出码判断执行结果，并检查下游所需分区是否已产出。外部调度投递任务结果；雪球续登仅向账号绑定的 QQ 私聊发送二维码，见[雪球重登录](references/xueqiu.md#雪球重登录)。

## 验证

修改后运行语法检查，并用对应脚本的 `--help` 检查参数：

```shell
uv run --locked python -m compileall "<path-to-skill>/scripts"
uv run --locked python "<path-to-skill>/scripts/xueqiu_relogin.py" --help
```

涉及认证、采集和写入时，按来源参考文档用本地样本或 `_test` 表验证。记录实际执行范围、分区、行数和未验证的外部服务；完成后清理测试表，不提交凭据、数据或下载包。
