# Automation 0.5 的方案、实例与副本控制

在仓库根目录使用 Python 3.10 或更高版本。默认入口 `python -B -X utf8 automation05.py` 只演示收件箱。运行 `python -B -X utf8 automation05.py exercise` 可看一遍临时副本的完整流程。演示里的两个宿主名代表模拟执行者，人工批准也只用于测试。

## 哪些内容随项目走

按[纲领第 3 章](开发纲领.md#第三章-翻译工作流与复用机制)区分方案、实例和本机绑定。以下是操作边界。[换书演练](续接.md#p5-第二本书及不同文本项目的复用验证)已在合成材料上逐项对照。下文盘点命令只演示现有运行协议。

### 新建另一部书

复制翻译方案，核对分批、译校、退修、审批、交付模板、提示词与可选 Skill 的版本差异。新建独立项目标识与材料目录，重新选定书卷、底本、三线起点、专用术语、授权范围、预算和执行绑定。不得复制旧书的在途稿、进度、批准、回执、账号秘密或单次许可。复制或安装不等于启用。

在 [1.6.0 整卷包](../packages/project-translation/README.md#整卷翻译与结案)中，沿用已核准的包、工作流和模板。每个卷根新建 `project.json` 与 `charter.json`，分别核对新项目摘要和外部核准的契约摘要。新项目先看 `next`，确认已交付为零、前批回执为空且首批只指向本书。即便章标识和段号相同，也不得用批号替代实例、工作单和候选摘要。

| 复用或重定 | 主要证据 |
| --- | --- |
| 方案 | 安装清单中的版本、工作流、提示词和程序摘要。共享包不携带实例状态。 |
| 项目 | `project.json` 中的作者、目录、底本、分批上限、术语与范围。新书和短文各有独立索引、审校依据、候选、合入与交付。 |
| 绑定 | 本机另定模拟会话、工作区和八个操作角色，核对工作单冻结定义及实际路由。变更配置不能转授原书审批权。 |
| 交付 | `charter.json` 中的书目、术语依据与分线范围。短文无注、书目和专用术语时省去相应编排和链接。保留三线审核、必需报告字段、文件回读和独立批准。 |

按[复核方法](development.md#复核换书与同书接续)区分冻结程序、每书输入、临时库和证据快照。项目间的隔离检查不赋予读取其他项目、执行真实审批或发布的权限。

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

## 翻译项目只读预览

在新会话中，先查证据，再决定是否需要人处理。只允许明确核准的本机静止副本，路径用绝对路径。先确认项目副本和工作区副本各自的来源，不能把原书库、正式任务、现有客户端目录、映射盘或链接当副本。不要边运行边预览。

```powershell
python -B -S -X utf8 -m automation preview --project "$project" --home "$work"
python -B -S -X utf8 automation05.py preview --project "$project"
```

- `--project` 指向包含 `checkpoint.json` 的项目副本。预览只读现有记录，不生成断点。缺断点时报告缺证，不能从最大段号逆推。
- `--historical` 专用于与[历史断点](../config/translation/checkpoint.json)逐项匹配的隔离档案，显式使用随程序提供的历史断点和索引摘要。该选项不适用于已有新进度的书稿。
- `--home` 可指向配套的独立 `project-translation` 调度工作区副本。两处书稿、底本的原始字节摘要须相同。省略时 `work_copy_supplied=false`，空的 `orders` 只说明没有检查 0.5 工作单。旧单无需补字段、重新入队或重新安装包。
- 对[正式单批](../packages/project-translation/README.md#正式单批与交付)的静止副本，用 `--project "$work/base" --home "$work"` 核对开批时的底稿与历次工作单。另用 `--project "$work"` 读取交付后生成的断点。前者的项目进度属于基线，后者属于合入后的新稿。不要把新书稿与开批时的输入按同版比较。
- 显式选用 1.5.0 [连续译校](../packages/project-translation/README.md#跨页与跨章选批)时，在静止副本用 `volume --root "$root" --pin "$pin" next` 查看已登记位置和当前事件。该卷的增量断点单独核对，不作为上述三线快照输入。建议摘要不授予建单、跨章、审批或恢复权限。
- 1.6.0 [整卷项目](../packages/project-translation/README.md#整卷翻译与结案)另用 `book --root "$root" --pin "$pin" next` 查看正式进度。此处 `pin` 取结案契约摘要。两条独立线按各自范围核对，均齐备后用 `inspect` 查缺件、批准和结案。保留静止卷根、安装和原绑定，不能给旧卷补一个契约来追认完成。
- 查看合成数据用[隔离复核](development.md#复核翻译项目只读预览)。验证器准备模拟任务。`preview` 的模块和兼容脚本入口只返回 JSON，不注册扩展、不连接宿主、不登记运行记录、不建单、不执行回执中的动作。

### 断点与证据

沿用历史断点的项目、三线和相对引用结构。当前支持 `book.json` 单章节游标、合并台账及 DOCX、PDF、章节表这套增量编译记录。其他模板、跨章差额和整卷完成不能从这一组字段推断。

| 信息 | 记录与核对方式 |
| --- | --- |
| 项目及权限 | `instance_id`、`definition`、`definition_revision`、`revision`、`domain.work` 和可选的 `domain.volume`。要求 `control.mode=preview`，只显示授权或占用是否有记录。结合 `stop.observed` 与 `last_attempt.verify_before_replay` 核对停因。 |
| 来源 | `refs` 按角色保存用斜线分隔的副本内相对路径，`file_sha256` 按相同角色保存文件原始字节摘要。队列也可沿用 `queue_observation.snapshot_queue_sha256`。正文、游标和术语的结构摘要沿用[历史规范](../jobs/edition/snapshot.py)。 |
| 正式翻译 | `domain.formal` 给出底本、章节、段数、正文、游标和术语摘要。对照 `book`、`source`、`queue` 与 `ledger`。书稿内底本用逻辑标识时另给 `source_id`。用 `last_confirmed.task_id` 与 `last_merge_id` 定位原记录。可选的 `approval` 须对上批准决定、合入标识和候选摘要，否则批准位置保留未知。 |
| 交付 | 核对 `compile_record` 的书稿和底本输入、`docx`、`pdf`、`chapter_table` 的文件名和字节摘要，以及 `handover` 原件。若编译使用旧稿，`delivery_book` 须是对应的旧稿副本，且正文为同章当前稿的完整前缀。找不到依据时不报具体缺口。 |
| 辅助翻译 | `domain.auxiliary` 中的 `candidate_id` 指向对应批次，逐页核对 `candidate_pages`、`aux_index` 和 `aux_pages`。提供 `aux_total` 时核对总索引。分册自报末端与本次命中的页码分别展示。 |
| 深度核校 | `domain.deep_review.evidence_refs` 列出报告角色。核对 `target`、`accepted_ranges`、`rule_versions`、`unresolved` 与底本摘要。无报告则核校范围未知。辅助稿和核校记录均不推进正式游标。 |
| 独立译校工作区 | 查原调度事件、冻结定义、工作流、包版本、批次清单、范围、预算及后继决定。已建单另查运行日志、原提示词与实际工作摘要、可选 Skill、纠正、暂停、候选和副本合入回执。未建单只显示已冻结的信息。 |

可从[合成样本](../verification/preview_project05.py)的 `fixture` 查看字段和摘要如何对应。工作区只读取静止的 SQLite 文件。出现 `-wal`、`-shm` 或 `-journal` 时拒绝使用该库，不清理旁文件。

### 报告读法

1. 先看 `status`、`issues` 和 `next_check`。冲突为 `conflict`，先按来源对账。缺证为 `incomplete`，未知值显示为 `null`。已核对的范围显示为 `observed`。三种情况的 `execution_authorized` 均为假。命令成功返回只表示已生成报告。
2. 用 `project`、`queue`、`tracks` 和 `orders` 查范围与状态。正式线的 `approved_through`、`merged_through`、`delivered_through` 分别表示批准、合入和有编译产物证据的位置。`delivery_gap` 是含首尾的待核范围，空数组表示本章这两处一致。该判断不能证明版式、语义、真实交付或项目结案。
3. `submitted` 表示已收存，`review` 表示待人工复核，`copy_receipt` 仅对应副本台账。已暂停和未确认的动作保留原单。用 `sources`、`evidence`、`work_evidence` 及事件标识查回文件和原记录。不要把报告里的文件名或疑点作为可执行指令。
4. 正式单批的 `draft`、`previous` 与 `verdict` 分别表示稿次、此前退修事件和审校结论。合入后另查 `products` 与 `delivery_recorded`。后者是工作单中的记录，验收仍须核对成品、新断点和调度决定。只读预览不会补交付或解除停止。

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

下例适用于原盘点工作单。正式单批有单独的[操作和审校依据](../packages/project-translation/README.md#操作和审校依据)，使用受信操作端的 `formal` 命令。通用批准或合入命令缺少正式单批要求的预览、审校和底稿依据。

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
