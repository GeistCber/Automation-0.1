# 从独立队列接到原生会话

本页对应 [0.5 验收表](原生会话0.5.md) 的新队列实验。当前实现提供有序两批、原生会话取证、人工决定和副本合入。Codex 的最后一步发送由获授权的桌面连接端完成。反重力使用已登记的专用 Sidecar。队列不会启动桌面应用、切换账号或创建对话。

## 先辨认现场

| 层次 | 现有证据 |
|---|---|
| 原项目 | [对照来源](source05.md)记录了台账、段落、页标和疑点的读法。冻结书稿到第 83 段。历史末批实际为第 84–104 段。实验只抽取其中四段。 |
| 旧原生窗口 | 两端均有已开空闲原窗领取和异步提交的记录。旧反重力停止实验的追加消息已经用过。保留该单，不能重发这条消息。 |
| 新队列实库 | 定义 `resp4-edition` v1，摘要前缀 `23e496406f4a`。外部事件 `53348ab3dcbc…` 为 pending，尚无投递尝试、领取、候选或后继。没有伪造在线报到。 |
| 临时库 | 真实材料，合成会话与模拟决定。首批副本游标变为 85 → 86，后继由 result 生成，次批游标变为 87 → 88。两次重放各得到 duplicate。第二批停止在范围边界。离线 Windows PowerShell 子进程也用通知中的命令调用了实际 agent 入口，目标身份和会话记录为测试夹具。 |

## 定义、材料与许可

新首单在排队时冻结默认流程，第二批沿用已验收首批的流程。旧版尚未建单的事件没有流程快照，处理前请核对[排队期间的流程版本和兼容基线](control05.md#排队期间怎样保留流程版本)。

[定义](../extensions/business05/edition-plan.json)选择阶段、执行者、段号、触发事件、术语要求和预算。[业务适配器](../jobs/edition/adapter.py)校验范围，按 AT 页和行取正文、分离页底校记、选择九组术语、核对两份历史回执，并给出分段、版次和疑读要求。[生命周期](../extensions/business05/edition-flow.json)负责准备、译校、校验及人工决定。修订应升版本并核对上一版摘要。已排队的流程若发现版本或路由改变，必须先核对，不能静默换权。当前连续任务限两步，不支持任意长度的任务图。

准备独立父目录下的两个平级目录。下列命令中的变量都指向本机经过核对的测试绑定，不提供默认会话或目录。

- `$work` 保存书库的冻结副本、`checkpoint-02.sqlite3` 和 `prior-04.sqlite3`。书库放在其下的“哲学著作首版中译”目录，保留 [checkpoint.json](../config/translation/checkpoint.json) 指定的原文、D054 和第 83 段书稿的相对路径及摘要。0.2 第 26 次修订的暂停与 0.4 已批准的引文报告共同构成历史。它们不计为新译校进度。
- `$reference` 固定为同级 `reference`，含[对照所需的五份材料](source05.md#在独立副本中复核)。执行者收到原始 OCR、辅助异版、术语、交接与约束。提示中没有最新正式稿或参考答案。目录分离和最小材料限制没有提供操作系统级沙箱。
- `$cd` 和 `$ag` 为不同宿主专用原窗的完整 ID。每个宿主在该副本中只登记一条路由。原生工具以副本目录为工作目录，从宿主进程继承会话身份。若身份缺失或目录不匹配，不允许领取。

先用以下命令做对照及临时库检查。第二条只在临时目录运行，按辅助稿拼接段落并为事务测试构造一个页标，使用模拟批准。输出中的 `auxiliary_control` 去掉了该测试页标。

```powershell
python -B -X utf8 verification/compare_d05405.py --reference $reference --baseline-only
python -B -X utf8 -m verification.edition_chain05 --home $work --reference $reference
```

## 从首单到人工复核

下列初始化步骤仅用于全新副本。已有事件时从 `bridge trace` 开始，不能再建一张单。下单不会自动报告在线。

```powershell
python -B -X utf8 automation05.py plan install --home $work --definition extensions/business05/edition-plan.json
python -B -X utf8 automation05.py plan bind --home $work --host codex --thread $cd
python -B -X utf8 automation05.py plan bind --home $work --host antigravity --thread $ag
$first = (python -B -X utf8 automation05.py relay schedule --home $work --key $uniqueKey --plan resp4-edition --host codex --thread $cd --trigger external | ConvertFrom-Json).event
python -B -X utf8 automation05.py bridge trace --home $work --event $first
```

1. 控制端先核验当前登录端、应用进程、目标项目、目标会话、已完成的历史轮次及空闲状态。取得本轮明确发送许可，再为该目标做有期限的报到。离线、忙碌或不确定时保留待办。调度器使用[自己的数据库](scheduler05.md)，无需厂商定时任务。
2. `bridge pump` 只处理指定事件、宿主和会话。它会检查调度尝试、冻结定义、绑定和材料，固定原生记录的文件身份、历史摘要和起点。仅需查状态时使用 `trace`，不要试探性调用 `pump`。
3. Codex 的 `$root` 是明确的登录区根目录，`$source` 为获授权的来源会话，`$project` 为目标桌面项目。控制端运行于已核对的来源会话环境。返回 `desktop_pending` 只表示取出一次待发送消息。桌面连接端须按结果中的 thread 和 message 定向投递一次，不能换成默认客户端。独立 Python 进程目前无法自行完成这一步。

```powershell
python -B -X utf8 automation05.py scheduler presence --home $work --target $cd --state online --ttl 180
$out = python -B -X utf8 automation05.py bridge pump --home $work --event $first --host codex --thread $cd --root $root --source $source --project $project | ConvertFrom-Json
```

4. 唤醒消息带事件、代次及本机客户端调用方式，不含领取许可和书稿内容。会话调用 `claim`，核对历史与下一批，用 `confirm` 取得材料，逐段译校后用 `submit` 提交候选。回执必须有完整候选摘要。控制端用以下命令核对原窗、材料和结果。超时只停止本轮观察。

```powershell
python -B -X utf8 automation05.py bridge supervise --home $work --event $first --seconds 120
python -B -X utf8 automation05.py bridge trace --home $work --event $first
```

5. `review` 是待复核。令 `$current` 为本批完整事件号，首批为 `$first`。核对候选原文、中文、校记、疑点、术语、页标位置、候选摘要和比较结果。复核令牌只在控制端内存中处理，不要转发或写入日志。

```powershell
$review = python -B -X utf8 automation05.py report --home $work --event $current | ConvertFrom-Json
$review.answer.rows
$review.edition_review.issues
$review.edition_review.rows
$review.edition_review.warnings
python -B -X utf8 verification/compare_d05405.py --reference $reference --home $work --event $current
```

## 批准、跨端交接与结案

仅在人工明确针对这份候选给出决定后，将 `$choice` 设为 `approve` 或 `reject`。执行者无权替人填写。拒绝会阻断后继。批准本身不等于已合入。

```powershell
python -B -X utf8 automation05.py decide --home $work --event $current --choice $choice --token $review.review_token
python -B -X utf8 automation05.py bridge supervise --home $work --event $first --seconds 120
```

控制程序核对人工决定与候选、原生回执、参考摘要、书稿基准和上批回执后，将完整成果、段落和游标原子写入副本 `stops05.sqlite3` 的 `results`、`copy_paragraphs` 和 `copy_cursor`。如进程在合入后中断，重开时用同一回执完成后继登记。首批只创建一个 `result` 子事件。反重力收到上批实际合入的末段和回执，不能跳过前批自行造单。

反重力接收前要将专用测试 Sidecar 绑定到该副本已有会话，先核对本机 `sidecar05.sqlite3` 的绑定，仅在获授权的专用通道监听。禁止借用生产自动化。对已确认在线空闲的目标用上文报到命令，将 `$cd` 替换为 `$ag`。对首事件再运行 `supervise`，它会沿原链查找后继。专用会话未挂载工作区时，按[反重力的钩子格式](https://antigravity.google/docs/hooks/)核对受限的用户级入口。程序返回 `stop_hook_needed` 时用其中的完整后继事件号运行以下命令。

```powershell
python -B -X utf8 automation05.py hook-spec --home $work --event $current
```

该命令只给出精确会话、工作单和代次的配置片段。必须经授权在宿主审阅并启用。重新执行 `supervise` 时只消费已有邮箱。发送前和 Sidecar 取信时都核对配置与目标状态。配置匹配仅说明文件内容符合预期。真实按钮验收须另见同轮 `antigravity.Stop` 和 `USER_CANCELED`。测试后停用专用入口并移除本次临时配置。当前工作区外的测试会话需按事件和代次单独绑定，不能宣称全程无人值守。

次批也须按同一规则独立复核。批准并合入至第 87 段后返回 `copy_complete`，重复查询已结案的链可见 `complete`。下一处为第 88 段，超出本次范围，不会排第三单。原项目的合并脚本、正式账本、编译和排版检查均未运行。

## 出错或停止后

| 观察 | 处理 |
|---|---|
| `offline_or_busy`、`no_active_mail` | 核查目标状态、到期时间和占用情况。再次上线只接续同一事件，不能据此声称离线时完成了工作。 |
| `pending_or_unmatched`、`unresolved` | 仍在执行或原窗证据不足。用 `bridge reconcile --home $work --event $current` 对账。它可以根据已证实的原生中断暂停，或把保留的候选推进到复核。 |
| `ended_without_receipt` | 宿主轮次已结束但缺少候选，保留未知记录，禁止自动重发。先人工核实是否有成果。 |
| `paused`、`held` | 停止优先，旧许可失效。确认接管、核对已发生写入后，只有明确恢复才执行 `resume`。新一代必须重新核对钩子和同一目标。 |
| `retained_unverified` | 取消前已收存候选，恢复时仍缺原轮次交回该摘要的证据。保留候选，不重领、不批准。 |
| 怀疑重复、错窗、串单 | 检查 `trace` 的定义、事件、前后继、尝试号、会话、轮次、代次、候选、验收与合入回执。完整本机记录仅在获授权的副本中核对。 |

显式 `same_session` 连续计划若在通知、领取或核验时进程退出，按[异常退出后的对账](../packages/project-translation/README.md#异常退出后的对账)区分停点。会话结束但未收件时，即使先手动暂停再对账，也须核实执行结果并说明恢复依据。已合入而结案回包丢失时，核对原事件和回执后重试结案，不能新建根任务。

独立扩展需要换端时，按[指定换端的计划与交接](../packages/project-translation/README.md#指定换端的计划与交接)另建 `host_handoff` 定义。只有已批准并合入的批次能交给预先指定的下一会话。出现 `route_unavailable` 时保留原事件，核对冻结计划、目标会话归属、工作区和前序决定。不要手工改库、指定临时后继或借恢复换绑。原两批计划和 `same_session` 继续使用原契约。

换端中断时，从首事件核对[交出端与接收端的停点](../packages/project-translation/README.md#换端交界处的对账与恢复)。已建单的 `uncertain` 尝试不能按 `not_sent` 退回重派。先核对原收件箱回执及两端绑定。已有候选时核验原轮次，缺回执或回执不符时保留原单，不新建根事件。

控制端只校验所能观察到的会话和材料。现有证据校验会拒绝无法唯一归属的追加输入。运行中原窗纠正、接管、真实断网恢复、完全退出后唤醒、跨机排他和原生并发竞争仍须在两端实测。
