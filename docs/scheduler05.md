# Automation 0.5 · 独立调度

## 先运行离线演示

在项目根目录执行以下命令。演示用临时盘点库，结束后自动清理。

```powershell
python -B -X utf8 automation05.py scheduler demo
```

收件端首次离线，报到后才能收到盘点事件。第一次决定要求等待，人工恢复后生成的复点任务可以投给另一端。应看到 `offline`、`held`、`result`、`accepted` 四个值。

## 运行独立服务

以下各条命令共用一个全新的演示目录。请在同一台机器上使用本地磁盘。切勿将工作目录指向书库、历史实例或生产任务。

```powershell
python -B -X utf8 automation05.py scheduler serve --home .\lab-scheduler --poll 1
```

服务只检查自己的 SQLite 收件箱，无须启用 Codex 或反重力内置定时任务。它不启动宿主、注册系统任务、打开端口或发送桌面通知。默认每秒查一次，按 Ctrl+C 退出。加 `--duration 30` 可运行约 30 秒。也可以由外部启动器按需调用 `scheduler run --home .\lab-scheduler`，只检查一轮。两个入口的 `--limit` 均限制每轮新尝试数，默认 32。

在另一个终端向该目录登记一条测试事件。首次登记的目标默认为离线。将它标为在线后，在下一个调度周期查看本地邮箱。

```powershell
python -B -X utf8 automation05.py scheduler enqueue --home .\lab-scheduler --key count-A-1 --trigger external --target receiver-A --scope count-A
python -B -X utf8 automation05.py scheduler list --home .\lab-scheduler
python -B -X utf8 automation05.py scheduler presence --home .\lab-scheduler --target receiver-A --state online --ttl 60
python -B -X utf8 automation05.py scheduler mail --home .\lab-scheduler --target receiver-A
```

`mail` 显示工作事件 `event`、通知尝试 `attempt` 和目标 `target`。重复读取会得到同一条未确认通知。收件端须按尝试号去重。下例用 PowerShell 从本机演示邮箱读取一条通知，先记录已收件，再模拟可信盘点程序已验收并生成后续任务。演示编号不能作为真实业务验收证据。

```powershell
$message = python -B -X utf8 automation05.py scheduler mail --home .\lab-scheduler --target receiver-A | ConvertFrom-Json
python -B -X utf8 automation05.py scheduler reconcile --home .\lab-scheduler --event $message.event --attempt $message.attempt --outcome delivered --evidence demo-inbox-1
python -B -X utf8 automation05.py scheduler finish --home .\lab-scheduler --event $message.event --attempt $message.attempt --outcome accepted --evidence demo-check-1 --next-target receiver-B
python -B -X utf8 automation05.py scheduler show --home .\lab-scheduler --event $message.event
```

在 A 结束后，B 的结果事件已落库。B 离线时保留待办，重新报到后才能收到通知。要验证到期调度，使用新的业务键和 `--trigger timer --due <Unix秒>`。人工事件用 `--trigger manual`。结果事件只能由前序决定产生。

## 程序接口

```python
from pull05.scheduler import Scheduler, run_once

with Scheduler(home) as queue:
    event = queue.enqueue("count:17", "external", target="inventory",
                          scope="count-17", payload={"units": 4})
    queue.presence("inventory", "online", ttl=60)

def receive(message):
    receipt = local_receiver.store_once(message)
    return "delivered", receipt.id

results = run_once(home, deliver=receive)
```

`local_receiver` 由调用方提供。只向它传递三个标识。省略 `deliver` 会把通知放入本地邮箱。传入回调后，投递证据由回调提供，邮箱不会另发一份。回调必须实现自己的超时和白名单，不应缓存任务令牌或把提示词写入投递证据。

| 条件 | 调度器行为 |
|---|---|
| 同一个 `key` 和相同内容 | 返回原事件。目标、载荷、来源、范围或初始时间不同则拒绝。 |
| 目标未报到、离线、忙碌、心跳过期 | 保留 `pending`，不计尝试。目标按 `ttl` 续报状态。重连后的下一轮自动补查。 |
| 目标已有在途事件，或同一业务范围换目标 | 按目标和范围分别排他。只有明确未发出或上一次业务已作决定，才释放相应位置。 |
| 收件成功 | 回调返回 `("delivered", 证据编号)`。该事件继续占用目标与范围，等待业务决定。 |
| 明确未发出 | 返回 `("not_sent", 证据编号)`。允许下一轮使用新尝试号。超时本身不能证明未发出。 |
| 回调异常、无明确回执、进程退出 | 尝试保持 `uncertain`。重启不盲重发。核查收件记录后按同一事件和尝试号调用 `reconcile`。 |
| 轮次完成 | 宿主完成一轮不会自动让业务通过，须由受信验收端另行调用 `finish`。 |

### 决定、等待和停止

`finish(event, attempt, outcome, evidence, next_target=..., payload=..., due=...)` 把决定与至多一个后继事件写入同一事务。相同决定重放返回原后继，冲突或旧尝试被拒绝。可通过 `get(event)` 检查原始载荷、前序、当前决定与后继标识。没有提供新载荷时，后继沿用原载荷。

| outcome | 结果 |
|---|---|
| `accepted` | 通过，提供 `next_target` 才产生后继。 |
| `rework` | 退修，默认交回原目标，可指定新目标。 |
| `wait` | 已保存后继，同时冻结该范围，显式恢复后才允许下一步。 |
| `stop` | 冻结该范围，不创建后继。后续新键或换目标也不能绕过。 |

操作者还可直接冻结范围。若存在未确认的发送，先核查它是否已到达。冻结后禁止新尝试、隐藏本地待收通知、拒绝业务决定。已开始的外部发送无法靠冻结撤回，迟到的投递证据仍可对账。恢复解除冻结，仍须遵守在途记录和到期时间。

```powershell
python -B -X utf8 automation05.py scheduler hold --home .\lab-scheduler --scope count-A --reason stop --evidence operator-stop-1
python -B -X utf8 automation05.py scheduler resume --home .\lab-scheduler --scope count-A --evidence operator-resume-1
```

## 验证边界

调度器复用 `Inbox`，只写所选目录的 `scheduler05.sqlite3`。同一调度库内的排他与暂停不会自行传播到其他库。由应用把业务验收、原生停止、宿主身份与额度判断接到这些接口。调度器不直接读取或自动恢复 D054。该本地接口信任可访问数据库的控制端，不能单靠目录名、标识或证据字符串验证远端身份。

```powershell
python -B -X utf8 -m unittest verification.test_events05 verification.test_scheduler05 -v
```

测试覆盖真实 Python 服务子进程、另一子进程在投递中退出、同机套接字收件后断开、并发争抢、原子回滚及显式恢复。离线和忙碌由本地接收端状态驱动。未关机、未切断系统网络，也未在两款原生客户端退出后实测重连。机器或服务关闭期间不会执行，重新上线后只处理届时能确认安全的待办。
