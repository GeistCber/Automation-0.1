# Automation 0.2 · Windows 独立唤醒

## 先看本机进度

**本机任务已经登记。** 在 Windows 任务计划程序中找 `Automation02-D054-Antigravity`。它只获准对保留实例的 D054 第 11–12 行做一次反重力核校。原来的 Codex 跟进“反重力接手 D054 核校”已暂停，保留历史。不要同时恢复旧跟进、手动派发或用 GPT 测试库覆盖原实例。

双击本机 `D:\Automation\反重力接手实测-01\查看独立运行结果.cmd`。也可从本仓库目录运行以下只读命令。程序目录沿用 0.1 仓库名，运行版本为 0.2，数据库协议仍为 0.1。

```powershell
$binding = 'D:\Automation\反重力接手实测-01\watch.json'
$instance = 'D:\Automation\内核实测-01'
python -B -X utf8 watch.py show --binding $binding
python -B -X utf8 watch.py status --binding $binding
python -B -X utf8 main.py audit --home $instance
python -B -X utf8 main.py results --home $instance
Get-ScheduledTaskInfo -TaskName 'Automation02-D054-Antigravity'
```

`show` 用本机时间显示最近唤醒、最近额度、重置时刻和首次未检测到桌面进程的检查时间。`status` 提供更完整的记录，包含 UTC 时间和进程计数。`audit` 与 `results` 直接查询翻译任务记忆。

## 完全退出后的检验

保存其他会话的工作，正常退出所有承载 Codex 的 ChatGPT 桌面实例以及独立 Codex CLI。关闭单个窗口可能仍有托盘、App Server 或辅助进程。保持电脑开机、清醒、当前 Windows 用户已登录且网络可用。无需打开反重力桌面端。

任务每三分钟唤醒一次。在第一次未检测到桌面和 Codex 进程时，会提前执行一次真实的 `agy usage --json`。等待一个唤醒周期再加上查询用时，双击本机查看入口即可看到证据。只有查询前后均未检出相关进程、且拿到有效额度数据才会写入 `exit_checked`。这是前后取样，不是持续监视。若额度尚未恢复，可以重新打开 Codex，记录会保留。要实测完全退出后的真实写回，额度可用时仍要让这两个桌面实例和 Codex 后台进程退出，并给核校留出时间。

| 运行状态 | 对原暂停库的影响 |
|---|---|
| `wait_quota` / `sleeping` | 无写入。根据窗口重置时间安排下一次读取，最多间隔六小时，最早在重置时间过 30 秒后的唤醒中复查 |
| `wait_exit` | 有额度但仍检测到桌面进程。等待完全退出，随后重新核实额度 |
| `retry_read_only` | 额度不明确、超时或遭拒且原断点未变。30 分钟后再读 |
| `completed` | 第三份报告已写入并重新打开数据库核对。停止再派发并请求 Windows 禁用任务 |
| `needs_review` | 断点、文件、回执或在途状态需要检查。阻止进一步派发，保留现场并请求禁用任务。查看 `status` 的 `error` 及 `main.py history` |

首测时 Gemini 额度是 0%，显示重置时间为 2026-12-31 16:26:34 北京时间。是否执行由实际可用额度决定。五小时窗口显示 disabled 时只看其他有效窗口。数据缺失或格式异常不会授权调用模型。读取额度和交接请求仍依赖反重力 CLI 的登录、模型权限和网络。系统休眠、关机或退出 Windows 登录时本配置无法执行，恢复登录后由 Windows 补跑错过的触发。

## 数据与控制边界

| 组件 | 具体职责 |
|---|---|
| [注册脚本](../../windows/Register-Wake.ps1) | 使用当前用户的普通权限，配置系统 Python、绝对路径、时钟触发及并发忽略 |
| [独立入口](../../watch.py) 与 [唤醒记录](../../kernel/wakeup.py) | 选取策略，串行运行，持久化唤醒结果 |
| [桌面退出实验](../../extensions/windows_trial.py) 与 [可控扩展](可控扩展.md) | 原绑定沿用桌面退出实验。回查时间、是否要求桌面退出、失败处理均由唤醒策略决定 |
| [额度解析](../../adapters/antigravity_quota.py) | 从 Gemini 各有效窗口取最低余量，不使用 Claude、GPT 或旧账号的配额 |
| [受限单批任务](../../jobs/guarded_review.py) | 核查目标数据库、原历史、输入文件和反重力可执行文件。只允许原计划的最后一批 |
| [交接协议](../../kernel/transfer.py) | 先让新会话复述七项断点信息，再在同一事务中复验、恢复和领取，第二轮才发送本批核校材料 |
| [ACP 接口](../../adapters/antigravity_acp.py) | 直接启动隔离的反重力 CLI，使用同一会话的两次请求，拒绝工具及额外权限请求 |

- `D:\Automation\内核实测-01\memory.sqlite3` 原有 26 条事件、2 份回执、人工暂停，无在途尝试。核校成功后第三份报告和进度在同一事务提交。重新打开核验原历史摘要、七项交接确认、同一反重力会话的两轮请求、双语引文和最终进度。没有书稿合入权限。
- `D:\Automation\反重力接手实测-01\wake.sqlite3` 单独记录 Windows 唤醒和决策。无额度时不向翻译记忆追加无关事件。调度器忽略重叠实例，唤醒记录使用 SQLite 写锁，业务领取再次核对版本，每批只能有一份回执。即使终态后 Windows 禁用操作失败，终态记录也会阻止重发。
- 若进程已领取任务后崩溃，既有尝试会保留下来。再次唤醒不会自动重做。网络上一次请求是否已扣费无法仅凭本地事务判断。
- 只使用独立副本和 Google 签名的单文件 CLI。不会调用原翻译项目脚本，不启动原 Sidecar，不切换账号或启用付费。保留的 Codex 任务没有充当调度器或备用执行者。

## 暂停或迁移

暂停未来触发用 `Disable-ScheduledTask -TaskName 'Automation02-D054-Antigravity'`。已经进入执行阶段的一批可能仍会提交。只在原断点仍一致、没有未结尝试且没有终态记录时，才可用 `Enable-ScheduledTask` 恢复人工暂停的 Windows 任务。不要删除历史或重建数据库来绕开保护。计划任务的结果码 0 表示这一次检查正常结束，核校完成以回执为准。

要在另一台电脑部署，先停用旧机触发器并等进程退出，再复制完整独立实例和程序。新机需有 Windows 任务计划服务、带 pythonw.exe 的 Python 3.10+、已登录且签名有效的 Antigravity CLI。先用 `main.py audit` 核对书库副本。当前绑定只面向与这次样本相同的最后一批，其他书目需要新的业务定位和验收规则。

```powershell
# 仅用于新机器。以下路径按新机实际位置替换。
python -B -X utf8 watch.py draft --home 'D:\Automation\内核实测-01' --agy 'D:\Automation\反重力接手实测-01\agy.exe'
```

`draft` 只显示待核对的 JSON，确认目标、目录和批次后用编辑器另存为独立运行目录的 `watch.json`。注册时校验签名、程序和快照，已存在同名任务时拒绝覆盖。注册将授权 Windows 在符合条件时实际派发最后一批。

```powershell
.\windows\Register-Wake.ps1 -Binding $binding -Python 'C:\Python314\python.exe'
```

## 2026-12-28 首测证据

- 20:13，Windows 自行触发任务。系统服务 Schedule 的进程 2668 启动 `pythonw.exe` 5412，后者启动 `agy.exe` 29380。取得真实 Gemini 周额度 0%，决策为 `wait_quota`，任务返回码 0。当时两套桌面进程仍在，`exit_checked` 为空。
- 20:16，再次按时唤醒，决策为 `sleeping`，未重复联网，返回码 0。原暂停库 SHA-256 仍为 `0f20de5f5fc9c4a9fea20651a2eb4d616707d41daa3b5efd6af9f6ea1ac46494`。
- 离线验证可运行 `python -B -X utf8 -m unittest discover -s verification -v`。另有 `python -B -X utf8 -m verification.rehearse_wake --binding $binding`，只适用于待测暂停点。后者在临时数据库中模拟额度从 0 恢复及 ACP 回答，三次唤醒仅执行一次，得到第 35 条事件与第 3 份模拟报告，临时库随后清理。上述模拟不能证明真实反重力已完成核校。
