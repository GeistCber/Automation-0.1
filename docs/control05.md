# Automation 0.5 的方案、实例与副本控制

在仓库根目录使用 Python 3.10 或更高版本。默认入口 `python -B -X utf8 automation05.py` 只演示收件箱。运行 `python -B -X utf8 automation05.py exercise` 可看一遍临时副本的完整流程。演示里的两个宿主名代表模拟执行者，人工批准也只用于测试。

## 哪些内容随项目走

按[纲领第 3 章](开发纲领.md#第三章-翻译工作流与复用机制)区分方案、实例和本机绑定。以下是操作边界。跨书纯配置复用和统一的项目只读预览仍须按[开发路线](开发路线.md)验证。下文盘点命令只演示现有运行协议。

### 新建另一部书

复制翻译方案，核对分批、译校、退修、审批、交付模板、提示词与可选 Skill 的版本差异。新建独立项目标识与材料目录，重新选定书卷、底本、三线起点、专用术语、授权范围、预算和执行绑定。不得复制旧书的在途稿、进度、批准、回执、账号秘密或单次许可。复制或安装不等于启用。

### 重开当前任务

保留原项目和任务身份。先查冻结定义与版本、原文锚点、有效译法、在途或待审稿、停止原因、最后合入与交付位置。运行尝试和回执用于核对动作，书稿、台账及成品支撑业务进度。只展示证据引用，不展示令牌。证据冲突时先对账，不以新根事件代替原单。

### 同书换端

下一批的目标由用户预先写入[冻结计划](../packages/project-translation/README.md#指定换端的计划与交接)。同一项目保留原进度，前批达到原计划的继续条件后只移交获准的材料、前文与回执。接收端核对本端绑定并独立领取、确认和取得本批授权。不得用恢复命令给原生队列改派。

### 换设备与账号

重新确认目标的目录、工作区、账号、宿主、会话、模型与工具能力、读写范围及授权。不得复制登录态、执行许可或单次 Skill 授权。当前[单工作单快照](transfer05.md)只覆盖限定的旧业务。完整跨设备或跨账号迁移暂缓，未验证。

## 先跑一次独立盘点

下面的 PowerShell 示例创建一个临时的盘点副本。只在这个副本里执行。程序不会连接模型、启动桌面客户端或注册系统任务。第一次运行会停在人工复核。

```powershell
$lab = Join-Path ([IO.Path]::GetTempPath()) ("count05-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $lab | Out-Null
Copy-Item -LiteralPath .\extensions\business05\inventory.json -Destination $lab
$route = [guid]::NewGuid().ToString()
$definition = ".\extensions\business05\local-plan.json"
python -B -X utf8 automation05.py plan install --home $lab --definition $definition
python -B -X utf8 automation05.py plan bind --home $lab --host local-count --thread $route
$ticket = python -B -X utf8 automation05.py relay schedule --home $lab --key check-01 --trigger external --plan count-worker --host local-count --thread $route | ConvertFrom-Json
$event = $ticket.event
python -B -X utf8 automation05.py worker --home $lab --thread $route --mode invoke --listen 15
python -B -X utf8 automation05.py report --home $lab --event $event
```

本例的 `$route` 是新生成的本地进程绑定，不对应任何聊天。工作单的两项差异应为 A01 −2 和 B02 +3。账面数和实盘数保留原样。监听器最多等待指定秒数，找到一项就处理并退出。重启后发现该项已有结果时只核对结果。执行中断且尚未收存时，先对账，避免重复计算。

另建空目录重跑并将 `--mode invoke` 改成 `--mode pull`，可以看到同一张流程图、同一个计算函数的两种交付。前者由协调端把限定材料通过标准输入传给固定的独立 Python 进程，后者由盘点工作进程领取并计算。两者都绑定 `local-count`，留存本机执行回执 `worker_checked`。本地程序仅支持固定的逐项减法，不理解任意自然语言纠正。修改规则后需要新的授权和验证。

## 现有定义和存储位置

| 层次 | 修改位置 | 约束 |
|---|---|---|
| 定义 | [翻译](../extensions/business05/review-plan.json)、[盘点](../extensions/business05/count-plan.json)、[本地执行](../extensions/business05/local-plan.json) | 同一份 JSON 指定业务、范围、术语、触发事件、批量、材料与结果字节、可领取次数、预留百分比、执行者和流程。 |
| 流程与业务 | [注册表](../jobs/registry.py)、[核校规则](../jobs/translation.py)、[盘点规则](../jobs/inventory/adapter.py) | `flow` 为 null 时使用适配器默认图，也可内嵌[流程图](../extensions/business05/inventory-flow.json)。允许变更阶段名和条件，须满足动作契约。领取流程仍要求准备、一次执行、独立校验和人工决定这组能力。 |
| 实例 | `native05-*.sqlite3`、`stops05.sqlite3` | 冻结定义、交接、候选、暂停与副本成果。只有符合[单工作单限制](transfer05.md)的实例可按受限快照接续。不得把数据库当成可移植凭据包。 |
| 本机 | `definitions05.sqlite3`、`scheduler05.sqlite3`、`inbox05.sqlite3` | 绑定实际宿主、会话和副本工作区。换环境后显式重绑。默认不向任意原生会话发送消息。 |

更改定义前用 `plan show --home $lab --name count-worker` 取得旧摘要。编辑项目定义的副本，提高 version 后执行 `plan install --home $lab --definition $newFile --expected $oldDigest`。同名业务不能改变类型。新根任务使用选定版本，已有工作单与后继保留原有权限和图。带 `package05` 的排队单按摘要读取原定义。未绑定包的旧事件在定义变化后仍须人工核对。见[指令纠正和版本选择](revision05.md)。

## 排队期间怎样保留流程版本

使用 `relay schedule` 时，内嵌图随计划摘要固定。对 `flow: null` 的新首单，调度器在同一事务里保存事件、默认流程图及其摘要。重放相同事件键沿用原快照。新事件才读取当时的默认图。计划本身和 `plan show` 的摘要保持原样。直接建单和迁移的处理方式不变。

旧首单若尚未建单且缺少快照，只在当前默认图与 `fad58ae` 对应业务的兼容基线一致时继续。这个比对无法证明更早版本的原图。已建工作单仍使用自身的流程。连续译校的第二批继承已核验首批的实际流程。显式换版、路由变化或快照损坏仍需核对。

如果建单被拦截，保留原事件号和调度尝试。先核实计划、流程文件及调度库备份，恢复匹配的材料后再处理原单，不要换键重发。需要退回旧程序时，先停止派发并保留备份。旧程序不校验新快照，切勿用它接管尚未建单的新事件。

## 事件如何进入工作单

本节说明本机流程。需要原生会话时按[两批译校](native-queue05.md)使用单独的 `bridge` 交接。原生定义还要通过来源、目标、轮次、原窗回执和业务对照的验证。

1. `relay schedule` 接受 `external`、`manual` 或 `timer`，定时须带 `--due` 指定 Unix 秒。相同键和内容返回同一事件。同键不同内容报冲突。可信本机控制端负责登记外部事件。
2. [调度服务](scheduler05.md)收到接收者在线记录后把事件写入本地邮箱。离线、忙碌或等待时保留待办。独立盘点的 `worker --listen` 自行报到，并只取绑定目标。其它接收者需接入 `scheduler presence`、`scheduler run` 或 `serve`，再执行 `relay deliver --home $lab --event $event --remaining $measured`。启用预留额度时，缺少读数或余量不大于预留线均拒绝投递。这里信任控制端提供的读数，宿主内部 token 和真实扣费不受此限制。
3. 交接在 `claim` 后可见，匹配 `confirm` 回执后给材料。恢复时 `resume` 字段说明上次停止原因、批次、已匹配的引文数和下一处未匹配行，或尚待核对的货号。引文命中不代表整行已验收。只有一次有效的同范围领取能进入新定义工作单。旧原型互相之间保留历史规则。
4. 对已保存的候选，盘点程序独立复算。原窗候选由操作人核对会话和轮次后执行 `verify`，步骤见[原窗手册](运行手册0.5.md)。应用内工具校验本机环境中的会话编号和实际工作目录，不能隔离同一操作系统用户故意伪造的身份，也不能限制宿主其它工具的系统权限。

## 停止、接管和对账

* `scheduler hold --home $lab --scope count-worker --reason stop --evidence $reason` 冻结调度。待领工作单即使已经到达邮箱也不能领取。明确恢复调度使用 `scheduler resume --home $lab --scope count-worker --evidence $reason`。调度暂停不回收已发出的许可。
* 对正在执行的工作单，`pause --home $lab --event $event` 才会撤销当前许可并冻结业务。原生钩子也可在核对成功后触发冻结。停止不会撤销已落盘成果，也不能证明后台进程全部退出。
* `correct --text $instruction` 可让已领未提交的执行者重新确认。仅在允许改绑的非原生工作单上，才可在明确暂停、核实权限和预先绑定后用 `resume --host $hostName --thread $boundId` 换人，再用 `wake --local-outbox --remaining $measured`。这些操作均须带 `--home $lab --event $event`。原生队列恢复须保留原目标。已有候选只允许继续验收，不得换人重领。
* 工作单邮箱已写入但调度回执丢失时，重复执行原事件的 `relay deliver`。程序核对原事件、目标、投递尝试、代次和唯一邮箱记录，能确认则只补回执。证据不完整时保留待对账状态。外部程序已执行但没有候选时，先检查原执行端，禁止清空数据库或换键再发。

## 人工决定与副本合入

副本合入只证明已批准的候选计入该副本的成果台账。正式书稿写入、编译与成品回读须分别取证。下例中的本地消费者不适用于预排的连续翻译计划。

查看 `report` 后，由操作人选择 `approve` 或 `reject`。不要把复核令牌放入公开日志。下列示例仅在已明确决定后使用，变量取自该次报告和实际决定。

```powershell
python -B -X utf8 automation05.py decide --home $lab --event $event --token $reviewToken --choice $decision
```

批准时，使用同份报告中的完整候选摘要执行以下步骤。第一步仅把结果写入副本成果表。相同结果重放沿用原回执，冲突或副本材料变化会拒绝合入。最后一步可为本地审计消费者创建一条带成果摘要的后继事件。

```powershell
python -B -X utf8 automation05.py plan merge --home $lab --event $event --candidate $candidate
python -B -X utf8 automation05.py plan result --home $lab --event $event
python -B -X utf8 automation05.py relay finish --home $lab --event $event --next-target local/audit
```

若决定退回，只执行不带 `--next-target` 的 `relay finish`，调度范围停住，不产生已批准成果。后继 `local/audit` 是本地回执消费者，不会自动启动下一个 AI。任意操作人都不能依赖本例向真实书稿或库存系统发布结果。
