# Hermes 部署机启动示例

以下仅作部署模板，不会随插件安装或注册。请在目标 profile 的 `$HERMES_HOME/scripts/` 内保存启动脚本，将示例中的项目、Skill 和频道替换为实际值。`--script` 只传这个目录内的文件名，不能写插件入口的绝对路径、整条命令或命令行参数。每个启动脚本使用目标项目的 Python，不依赖 Gateway 的 Python、当前目录或交互式 shell 配置。

## 按计划业务日采集

以下示范一项**单次**东财盘中异动任务。先确定业务日与数据仍有效的采集窗口，再将日期写入启动脚本和计划；同一批次重试保留原日期。示例窗口为北京时间 15:05 至 15:09，实际窗口由部署方核实。保存为 `intraday-once.sh`：

```bash
#!/usr/bin/env bash
set -eu
project=/srv/quant-project
scripts=/srv/plugins/database-maintenance/scripts
python="$project/.venv/bin/python"
business_date=2026-12-01

if "$python" "$scripts/check_trading_day.py" --date "$business_date"; then
  :
else
  rc=$?
  if [ "$rc" -eq 1 ]; then
    printf 'Skipped: market closed on %s\n' "$business_date"
    exit 0
  fi
  exit "$rc"
fi

case "$(TZ=Asia/Shanghai date '+%F %H:%M')" in
  "$business_date 15:0"[5-9]) ;;
  *) printf 'Missed snapshot window: %s\n' "$business_date" >&2; exit 1 ;;
esac
exec "$python" "$scripts/fetch_eastmoney_intraday_changes.py" \
  --project-root "$project" --date "$business_date"
```

只有部署方确认后才执行注册命令。下例以暂停状态创建，核对时间、profile、目标频道、脚本超时和数据源就绪条件后再启用：

```sh
hermes cron create '2026-12-01T15:05:00+08:00' --paused \
  --name intraday-2026-12-01 --no-agent --script intraday-once.sh \
  --deliver 'telegram:<chat_id>'
```

不要把上面的固定日期脚本注册成每日任务。重复调度实时采集时，由外部编排固定每个批次的业务日并记录漏跑；关闭过期补触发，不以本次启动日替代错过的业务日。雪球组合调仓使用同一个日历检查和 `--date`；RiceQuant 也先检查，再调用 `fetch_ricequant.py --project-root "$project"`，不传 `--date`。

## 不依赖交易日的周期任务

例如每日验号，保存为 `check-accounts.sh`：

```bash
#!/usr/bin/env bash
set -eu
project=/srv/quant-project
exec "$project/.venv/bin/python" /srv/plugins/database-maintenance/scripts/xueqiu_relogin.py \
  --project-root "$project" --check-accounts
```

```sh
hermes cron create '0 8 * * *' --timezone Asia/Shanghai --paused \
  --name xueqiu-accounts --no-agent --script check-accounts.sh \
  --deliver 'telegram:<chat_id>'
```

启动脚本末尾的 `exec` 保留任务的退出码及标准输出、错误输出；不要追加会掩盖失败的成功提示。`--no-agent` 成功时将标准输出投递给 `--deliver`，空输出不会发送成功通知。正式启用前，可用项目 Python 单独运行日历检查和各入口的 `--help`，不必触发真实采集、验号或投递。
