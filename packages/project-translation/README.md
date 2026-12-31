# 独立译校扩展 project-translation

本目录维护 Automation 0.5 的独立译校扩展。**1.0.0 离线收件止于候选，另选正式单批、连续译校或整卷包的新根任务才有书稿和交付条件。** 同端连续批和指定换端按各自的冻结计划逐批核验、审批和合入副本台账。默认启动不安装这些包，不附书稿、私有提示词、会话绑定或真实 Skill。旧业务 `edition` 和历史任务继续用原绑定。

## 当前能力与交付边界

| 范围 | 当前实现和已验证的终点 | 不能据此认定的结果 |
| --- | --- | --- |
| 1.0.0 单批 | 按已授权的材料清单取材。[工作流](1.0.0/workflow.json)从准备、候选、核验到人工决定，终态为 `accepted` 或 `rejected`。[离线收件](1.0.0/delivery.py)只给候选引用和摘要，停在 `delivered / submitted`。 | 已收存不代表已通过核验。候选被接受也不能证明书稿写入、编译或交付。 |
| [同一会话连续多批](#同一会话连续多批)与[指定换端](#指定换端的计划与交接) | 1.2.0 和 1.3.0 为独立安装中的示例草稿。均按预列的同章连续段号执行。合成会话中逐批独立授权、确认、核验、模拟审批和副本合入，凭原回执接续。 | 尚未证明按书稿自动选批、跨章续译、真实宿主加载与人工批准。 |
| [正式单批与交付](#正式单批与交付) | `project-translation-formal` 1.4.0，显式安装并选用。合成会话对同一批退修、修订、再审、模拟批准、合入副本书稿和交付，重开只补缺项。 | 未验证真实宿主、真实译文和人工审批、跨页跨章、外部出版模板、发布或整卷结案。 |
| [跨页与跨章选批](#跨页与跨章选批) | `project-translation-volume` 1.5.0 根据已交付的前缀选取整段和所属注释，逐批回读多章校样，章界须另有复核决定。 | 手动触发，合成会话和预制译稿。无真实审批、无人值守派发或整卷结案证据。 |
| [整卷翻译与结案](#整卷翻译与结案) | `project-translation-book` 1.6.0 自首批冻结整卷方案。正式稿、辅助稿、核校报告分别验证，再回读 DOCX、PDF、EPUB 3，模拟批准后本地归档。 | 合成材料与受控模板。未验证真实人工判断、外部出版、任意编辑器另存或电子书设备。 |
| [整卷指定路线](#整卷指定路线) | `project-translation-route` 1.7.0 冻结每批的宿主与会话，交付、章界和交接核对后才可接续，按整卷流程归档路线。 | 仅在同一设备的合成副本串行验证。四类触发和原窗控制另设样本。实际会话身份、模型、加载、审批和换端未验。 |
| [受控候选交接](#受控候选交接) | 新根单独选用 `project-translation-receive` 1.8.0。运行时按本轮许可收正文，复用原审校及交付链。 | 两条离线换端样本。执行端无文件写权。真实授权、环境隔离和可信加载仍须核定。 |
| [历史成品对照](../../docs/chapter05.md) | 已有译稿的队列收存和镜像交付分别复演。 | 不能将两段记录拼为本包的正式端到端交付或整卷结案。 |

[三线配置](../../config/translation/translation.json)列有定位、检查辅助覆盖、对齐或补译、校验、合入预览、写入、编译、回读、更新交接和结案。整卷包分别核验指定范围的辅助稿和深度核校结果，保留各自回执。段数、页标、XML、脚注和疑点检查不能替代语义、逻辑、术语与漏译审校。

按[完成条件](../../docs/开发纲领.md#25-完成条件与接续)区分执行、批次和项目。新增交付条件须由实现该条件的新版本和明确选用它的新根任务生效。旧包、已排队事件和后继仍按原约定接续。下文保留各自的安装和复核步骤。

## 离线复核

在干净的工程副本根目录运行。下列测试自建临时安装区、工作目录和数据库，不需要准备书稿。

```powershell
python -B -S -X utf8 -m unittest -v verification.test_project_translation05
```

[测试](../../verification/test_project_translation05.py)含另一套段号、页码和术语的合成样本。它通过 [Lab](../../verification/translation_lab05.py) 调用正式的 `rules` 接口，检查安装没有自动选择，然后显式选版。在不同进程里分别排队、投递到本地收件箱、领取并确认、提交、重开及查重。测试进程只允许自己的临时工作区，旧版目录保护中的排除项仅做路径名比较，避免为核对名单访问外部目录。

如已有通过基线核对的隔离副本，可另外运行下面的命令。三个变量均为独立副本的绝对路径。缺副本时跳过本项，不搜索书库。

```powershell
python -B -S -X utf8 -m verification.project_translation05 --history $historyCopy --sample $sampleCopy --candidates $draftCopies
```

- `$historyCopy` 是 `内核实测-01` 或 `统一动作实测-04` 的副本根。只取项目子目录内的[七个来源](../../config/translation/translation.json)，逐文件比对[原始字节摘要](../../config/translation/project-files.json)并统计 CRLF。仅在临时 `reference` 目录复核，原档不进入工作单。
- `$sampleCopy` 是 `完整译校对照-05/antigravity-a` 或同级 `antigravity-b`。这里只用脱敏材料。固定 `material.json` 和十份输入的摘要，单独核对 `work.md` 及七组阅读附件的有序字节数和摘要。目录名不代表该宿主已执行任务。
- `$draftCopies` 是 `automation05-native-lab/comparison-05`。两次分别只读 `codex-a/candidate.json` 和 `codex-b/candidate.json`。确认后才将候选放入各自的临时工作区。A 在临时目录采用规范 JSON 编码，B 原字节已符合要求。对照两份原件和各段文字的摘要。输出只含测量值、标识和摘要。

[验证器](../../verification/project_translation05.py)要求附件改动、错误摘要和冲突提交均被拒绝，重复提交返回 `duplicate`，重开后只有一条 `stored`。出现其他状态先保留证据核对副本和版本，不更新历史期望值来消除差异。

## 安装与文件分工

以下为仓库中的实际分工。草稿工具和版本入口留在安装源旁。书稿材料位于单独的工作区，不要求现有项目迁目录。

```text
project-translation/
├── definition.json        单批定义模板
├── 1.0.0/                 冻结的单批安装源
│   ├── manifest.json      身份、接口、依赖、入口与操作说明
│   ├── plugin.py          注册入口，配合 adapter.py
│   ├── workflow.json      候选处理流程
│   ├── config.json        材料与限制，配合 sources.py
│   ├── materials.py       批次与阅读材料
│   ├── candidate.py       结构核验
│   └── delivery.py        候选回执
├── skill_draft.py         创建隔离草稿
├── skill_plugin.py        可选阶段依赖
├── series_plugin.py       同端多批和连续性检查
├── handoff_plugin.py      指定换端，复用连续性检查
├── formal_draft.py        从已核对的单批源构建正式包
├── formal_plugin.py       断点、授权、修订关系与材料
├── formal_review.py       对照、审校、决定和唯一合入
├── formal_delivery.py     写出书稿、回读、断点及交付回执
└── formal_template.py     单章增量校样
```

下文的[版本操作](#修改提示词与沿用旧单)适用于已在独立安装中登记的包。

手动检查时也只在可丢弃的安装副本操作。先审阅本包源码与 [pull05/1 清单](1.0.0/manifest.json)。安装源目录与自动装载的 `extensions` 目录分开。以下是验证器所用的登记步骤，单独运行不会建单。

```powershell
$src = (Resolve-Path -LiteralPath 'packages/project-translation/1.0.0').Path
$pin = '14e55c7e96d31b5f4c3f84bf9dd3256dd994165eca4ab4f109219536887d7738'
python -m automation rules inspect --source $src
python -m automation rules install --source $src --expected $pin
python -m automation rules select --business project-translation --version 1.0.0 --expected $pin
```

| 文件 | 职责 |
| --- | --- |
| [plugin.py](1.0.0/plugin.py) 和 [adapter.py](1.0.0/adapter.py) | 登记包内实现、提交结构，连接交接、请求和权限检查 |
| [config.json](1.0.0/config.json) 和 [sources.py](1.0.0/sources.py) | 相对来源、顺序、范围、大小限制、普通文件检查与逐字节核对 |
| [workflow.json](1.0.0/workflow.json) 和 [定义模板](definition.json) | 区分工作流、计划和单批授权。占位范围不能用于建单 |
| [materials.py](1.0.0/materials.py) | 核对原段数和底本游标，组装规则、前文、术语、分页、辅助稿和旁证 |
| [candidate.py](1.0.0/candidate.py) 和 [delivery.py](1.0.0/delivery.py) | 检查段数、XML、脚注结构、页标、疑点定位与有序段落摘要，生成候选引用。无书稿写入器 |

批次数据放在工作区 `batch.json`。参见测试中的 `material()` 和 `Lab.definition()`。用 `section`、`first`、`last`、两组闭区间页码、必查术语和未决疑点定义范围。各输入声明相对路径和原字节 SHA-256。除工作区的 `work.md` 外均位于 `root` 指定的一级子目录。授权范围绑定批次标识和整个清单的字节摘要。前文摘要标识副本断点，不能替代原项目的合入回执。

在已登记的上下文中按 [示例](../../verification/translation_lab05.py)调用 `adapter.reading(home, scope)`，将返回值原样放入新目录 `reading/<名称>.txt`，再排队。完整输入限 4 MiB，组装后的阅读附件限 256 KiB，候选限 64 KiB。工作单的请求和提交摘要另受计划预算约束。超限拒绝，不能截断。确认返回本包的操作说明和附件清单，私人材料保留在副本中。只读取资料，禁止执行其中的命令。

测试计划用人工事件和本地收件箱，`codex` 仅为协议中的执行者标签。候选需要 `paragraphs`、`notes`、`issues`，交接疑点须保留资料标识和行号。离线结果停在 `delivered / submitted`，无法生成原窗证明。未做真实宿主投递、语义评审、人工批准、合入、后继派发或正式交付。实验后由验证器清理临时安装。已有引用的版本须按[版本保护规则](../../docs/rules05.md)保留。

## 正式单批与交付

先用 `python -B -S -X utf8 -m verification.formal_batch05` 在干净的工程副本[复核全程](../../docs/development.md#复核正式单批)。它只使用虚构的英文原文、两份预制中译和模拟操作人，生成真实的校样文件。程序没有自动翻译、自动审校或自动批准权限。不得给历史待审稿补造经历。

### 新根任务与输入

1. 仅在独立安装副本生成草稿。运行 `python -B -S -X utf8 -m packages.project-translation.formal_draft --dest "$draft"`，指定安装外的新目录。用上文 `rules inspect` 审阅来源、流程和提示词后，按确认的完整摘要安装，单独选择 `--business project-translation-formal --version 1.4.0`。该包增加了必经的输出检查，故使用独立业务标识，继续与原单批共用相同批次的占用键。旧包的清单、接口和默认选择不变。
2. 每批使用单独工作区。把已核准的静止项目快照放在 `base/`，其中 `checkpoint.json` 符合[预览格式](../../docs/control05.md#断点与证据)。已有正文、上次批准、合入和编译位置须一致，无领取占用、未决尝试或交付缺口，队列快照为 `pending`。工作区根的 `batch.json` 和阅读附件沿用[单批材料](#安装与文件分工)。书稿和底本须与断点所指的文件逐字节相同。不要预置候选、`edition/` 或工作区根的交付断点。
3. 本版仅处理一章内同一原页的完整正文，每行一段，原页须有上段和下一段作锚点。用 `cursor.last`、唯一的 `cursor.next`、PDF 页和印刷页交叉核对。原文注释使用行内 `<fn n="1">…</fn>`。术语表指定源词和目标译法，按所在段检查。校样模板将编号注释放在正文相应位置，保留文本，未还原斜体或双向脚注链接。
4. 从[单批定义](definition.json)另建定义。指定独立名称、`version=2`、`business=project-translation-formal`、`native=true`、`events=["manual"]`、一个获准宿主、`flow=null`。冻结包内 `formal-revision` 第 2 版。用 `plan install` 和 `plan bind` 分别登记计划与指定会话。无真实授权时只用上面的临时验证器。

范围为仅含一个对象的 `scope`。填写 `batch`、`sha256`（批次文件）、`checkpoint`（基线断点）、`release`（所选包）、`thread`（绑定的会话）以及 `roles` 中的 `reviewer`、`approver`、`writer`、`compiler`。三个摘要均使用完整值。角色名核对本地受信操作端的分工，操作系统账户与目录访问控制仍由环境管理。具体构造见 [FormalLab](../../verification/formal_batch05.py)。

### 操作和审校依据

操作端使用 `python -B -S -X utf8 -m automation formal --home "$work" <操作>`。除排队外均加 `--event "$event"`。有参数的决定通过标准输入交一份 UTF-8 JSON 对象。不要把令牌放入文档或日志。所有写操作均须各自获准。

| 操作 | 输入、结果与停止条件 |
| --- | --- |
| `enqueue --plan "$name"` | 仅按原定义建立手动调度事件。同一请求复用同一键。通过原有通知、领取、确认、提交、原轮次核验路径到达待审。执行端只向 `work` 中 `candidate` 给出的文件提交本稿，沿用原附件摘要协议。 |
| `compare` | 对照每段原文、前稿与本稿，显示变动、注号、阻断项、未决疑点和下一锚点。返回 `preview` 和本次预览摘要 `target`。结构对照随核验登记，复看校验同一结果。 |
| `review` | 提交 `target`、`reviewer`、`semantic`、`terms`、`omissions`、`blockers` 数组和 `verdict`。三类意见均须说明依据。结论可为 `return`、`reject` 或 `pass`。退修须列修改要求，有阻断项不能通过。保存意见并返回 `review` 摘要。 |
| `decide` | 提交下述共同字段、当前 `report` 的 `review_token`（字段名 `token`）和 `decision`。当前审校结论依次对应 `return`、`reject`、`approve`。批准只结束稿件审批。 |
| `merge` | 提交共同字段，改用写入者角色。复核原批准和底稿后，唯一写入方将书稿、游标、台账和批准对象随回执提交，再写出并回读 `edition/` 下的四个 JSON 文件。返回 `receipt`。 |
| `status` | 合入后核对回执，列出已回读的 `products`、缺项 `missing` 和完成层次。工作单已关闭时，批次仍可能有缺项。无写权限的操作者使用[只读预览](../../docs/control05.md#翻译项目只读预览)。 |
| `deliver` | 仅提交 `actor`（交付人）和 `receipt`。逐项补齐 `book.docx`、`book.pdf`、`chapters.tsv`、`compile.json`、`handover.json` 和根目录的 `checkpoint.json`。回读通过才记录完成并核对调度结案，无下一批。 |

共同字段为 `actor`、`target`、`review` 及预览中的 `candidate`、`base`。决定针对具体事件、稿次、候选附件、冻结定义与底稿。越过审校直接调用原批准或合入入口不会取得正式写入权限。

退修与驳回都会封存本稿并停止调度。仅退修允许在另获恢复授权、核对原单并显式解除该计划的停止后，用 `enqueue --plan "$name" --previous "$event"` 申请同批修订。原稿、原意见和退回决定均保留。初稿至多修订两次，每稿独立领取、核验与再审。重交退回稿的同一组译段会被拒绝。授权不足、预算超限或达到上限时停止。

### 按原回执恢复

- 工作单已有候选时核原稿和原决定。不要另建计划、改键重派或从最大段号推算进度。
- 已合入、尚未写完书稿时，`status` 提示 `verify_manuscript_files`。写入者核实后按原参数重试 `merge`，只写缺少的书稿文件。已有文件内容不同、链接或缺失的既有回执均须先对账。
- 已回读书稿但成品未齐时，交付人复用原 `receipt` 调用 `deliver`。先核已记账文件。未记账但已落盘的文件须与冻结模板的预期字节完全相同才补记。冲突时保留现场，禁止覆盖。成品齐全而结案回包丢失时，同一请求可核回原决定。
- 校样为单章增量 DOCX、使用标准简体中文字体映射的 PDF 和章节表。回读校验正文顺序、文件摘要、输入版本、台账、交接和新断点。阅读器须支持对应字体。通过只表示本批在隔离副本交付，无对外发布授权，也不产生整卷完成结论。

## 跨页与跨章选批

先在干净的独立工程副本按[复核方法](../../docs/development.md#复核连续译校)查看三批输入与回执。此流程不修改或接管 1.4.0 的单批工作区。

### 冻结项目与选段

1. 仅在隔离安装执行 `python -B -S -X utf8 -m packages.project-translation.volume_draft --dest "$draft"`。在安装外生成草稿，核对原正式包摘要及新增模块，按前述 `rules inspect`、`install`、`select` 流程显式选择 `project-translation-volume` 1.5.0。新根冻结第 3 版定义及 `volume-revision` 第 3 版。安装和选版均不派单。
2. 每卷使用独立根目录。按[虚构样本](../../verification/volume05.py)的 `sample` 构造 `project.json`。文件使用 `kernel03.graph.encode` 的 UTF-8 字节，外部核准的 SHA-256 为 `pin`。项目含 `instance`、`title`、`author`、有序 `chapters`、`source`、`glossary`、`through`、`limits`、包摘要 `release`、`host`、`thread` 及与正式单批相同的四项 `roles`。整卷输入、角色和授权一起冻结。角色来自受信操作端，系统账户和目录访问控制由外部负责。
3. 每个 `source.pages` 项包含连续的 PDF 页号 `pdf`、印刷页 `printed` 和有序 `parts`。段片含 `section`、章内段号 `number`、保留分界空格的 `text` 及布尔终止标记 `end`。跨页片原样拼接。段、注号均在章首从 1 起算，注释用 `<fn n="1">…</fn>`。原页位置和段片随锚点保存，译文按段对应，无须在分句或注内插页标。
4. `through` 是按全卷顺序累计的授权段数。只在首个未交付段所在章内按 `limits.units`、`limits.pages`、`limits.bytes` 取连续前缀。原文段以一个 LF 连接计算 UTF-8 字节。若第一段含注整体已超限，先停下。上下文、请求和回包还有各自的独立上限。上下文仅附选中的原页片段、已批准的最近三段原译文、术语及未决事项。

### 操作端与接续

操作端命令为 `python -B -S -X utf8 -m automation volume --root "$root" --pin "$pin" <操作>`。除 `next` 外，每次从标准输入接收一个 UTF-8 JSON 对象。各项操作分别需要相应权限，按原调度协议通知和领取。

| 操作 | 核对与效果 |
| --- | --- |
| `next` | 从第一批开始重验每个已登记批次的原工作单、决定、合入台账、材料和交付。返回 `batch` 和唯一建议，或 `reconcile` 及原事件、`boundary` 及章界问题、`end`。不会建单。 |
| `prepare` | 提交建议摘要 `target`。保留唯一批序和工作区，准备冻结底稿、原文、上下文、计划与绑定。重开须使用原件。 |
| `enqueue` | 另获许可后提交同一 `target`。手动排队只返回原批次工作区和事件，重试不换键。仅在退修并获准恢复后可附原事件 `previous` 申请修订。 |
| `compare`、`review`、`decide`、`merge`、`status`、`deliver` | 指定批序 `sequence`、事件 `event`，把[单批操作参数](#操作和审校依据)放入 `data`。在当前批的 `batch-0001` 等工作区写出累计书稿和校样。中断遵循[原回执恢复](#按原回执恢复)。 |
| `seal` | 交付人提交 `actor` 和 `event`。调度已结案、批准与每件成品均可回查时才登记 `batch-0001.accepted.json`。未登记的批次不能推进选段位置。 |
| `boundary` | 章末由审校人提交 `actor`、本次章界摘要 `target`、核对说明 `evidence` 和逐项对应的处理结果 `resolutions`。未查清时不提交。下一批绑定原决定摘要。卷末无后继，项目完成仍为假。 |

同一时刻只操作一份静止副本。预留、就绪、各稿事件和章界记录在卷根，工作单、调度及停止库在批目录。库或回执遗失、写入结果不明、同名异版或准备中断时须保留整卷现场对账，不能删除预留记录来重发。并发写入、分布式调度和整卷结案不在本次验证范围。

## 整卷翻译与结案

### 新根与冻结内容

在独立工程副本用 `python -B -S -X utf8 -m packages.project-translation.final_draft --dest "$draft"` 生成待审草稿。核对 1.5.0 原件及整卷模块后，按前述规则单独登记、显式选用 `project-translation-book` 1.6.0。定义和包内工作流 `book-revision` 均为第 4 版。旧 1.5.0 仍由 `volume` 处理，既有卷末不会追溯结案。

从首批开始使用新的独立卷根和 `book` 操作端。沿用[卷项目材料](#冻结项目与选段)，其中 `release` 为整卷包摘要，`through` 须授权全部正文。另按[合成契约](../../verification/book05.py)的 `charter` 生成规范 UTF-8 `charter.json`。外部核准的 `pin` 取契约文件 SHA-256，契约内的 `project` 固定 `project.json` 摘要。

| 字段 | 约束 |
| --- | --- |
| `version`、`template` | 版本 1，当前模板为 `annotated-zh/1` |
| `terms`、`bibliography` | 每个冻结术语各有一项依据。每条书目含唯一 `id`、`title`、引用章 `section` 与章内段号 `number` |
| `tracks` | `auxiliary` 和 `collation` 分别指定全卷一基序号 `first`、`last` 及规则版本 `rules` |
| `roles` | 另定 `auxiliary`、`collation`、`owner`、`archivist` 四个独立角色。正式批次和编译仍由项目定义的原四项角色控制 |

### 三线记录与整卷操作

受信操作端使用 `python -B -S -X utf8 -m automation book --root "$root" --pin "$pin" <操作>`。除 `next` 和 `inspect` 外，从标准输入提交一个 UTF-8 JSON 对象。角色名用于核对冻结分工，实际身份和目录写权限仍须由外部环境保证。

1. **正式稿**　沿用[连续译校的操作顺序](#操作端与接续)。各批另绑定结案契约和已批准修订记忆。先完成逐批回读、交付登记及章界核对。末批无后继。只有整卷覆盖、注释、术语、候选、决定与回执均核清时才可进入分线核对。
2. **辅助翻译**　`track` 提交 `line=auxiliary` 取得范围、规则、每段原文锚、原页及 `target`。操作人另行提交 `submit-line`，包含 `actor`、`line`、`target`、有序 `rows`。各行给出 `anchor`、辅助译文 `translation` 和 `questions`。在 `auxiliary/` 生成独立批次、分章与页码映射、总索引和回执。
3. **深度核校**　以 `line=collation` 单独取范围和提交。各行给出 `anchor`、`translation_sha256`、可在两版查回的 `source_quote` 和 `translation_quote`、异文 `variant`、引文 `citation`、概念 `concept` 及 `questions`。在 `collation/` 保留指定译稿版本、规则、逐段证据和未决问题。建议变更译稿须另走修订和批准。
4. **核对分线完成**　两线的 `questions` 都是数组。非阻断项记录 `question` 和 `blocking=false`，阻断项未处理时不能完成。以 `check-line` 加各自的 `line` 重查成果和下一锚点。两条线各按指定范围判定，均无权推进正式游标。
5. **编译**　`inspect` 核对三线证据，返回 `evidence`。编译人用 `compile` 提交 `actor` 和以该证据摘要为值的 `target`。在 `final/` 依次保存编译依据、书稿、章表、记忆、索引、书目、证据、DOCX、PDF、EPUB 3、编译记录和交接。读回链接和正文后才返回整卷批准对象 `target`。
6. **批准与结案**　负责人以 `approve` 明确提交 `actor`、整卷 `target`、`decision=approve` 及书面 `evidence`。归档人另以 `close` 提交 `actor`、同一 `target` 和批准回执 `approval`。归档逐件核验通过后才写 `close.json`。重新打开须重新验证全部证据。工作单完成、正式稿到卷末、三线交付、批准、结案及对外发布各有边界。

编译中断后核对 `missing`，由编译人按原依据补齐缺失的后缀。归档已落盘而结案回执未写时，按原批准和原角色重试 `close`。发现成品、批准、正式工作单、分线文件或档案内容冲突时先停止，保留整个现场。切勿删除回执或用其他版本重做。归档是本地复核材料，除成品外包括源稿、修订及分线证据。原数据库、工作单和绑定须随隔离工作区独立保留，不从归档恢复执行权。

## 整卷指定路线

另建新根。只在获准的独立工程中用 `python -B -S -X utf8 -m packages.project-translation.route_draft --dest "$draft"` 生成未启用的草稿。若指定候选阶段 Skill，须同时提供 `--source`、`--skill-id`、`--skill-version` 和 `--expected`，文件名为 `SKILL.md`，摘要按原始字节计算。无 Skill 与有 Skill 的包摘要不同。核对清单后按原规则分别登记和选用 `project-translation-route` 1.7.0，冻结 `routed-revision` 第 5 版。旧包继续使用各自原入口。

沿用[整卷契约](#整卷翻译与结案)。`project.json` 中的 `release` 为新包摘要，首端与首会话在建项时确定。`charter.json` 绑定项目摘要。负责人另核准同一卷根的 `route.json`，以规范 UTF-8 JSON 保存，摘要由操作端独立持有。结构见[合成示例](../../verification/host_matrix05.py)的 `inputs`。

| 字段 | 含义 |
| --- | --- |
| `version`、`owner`、`charter` | 整数 1、契约中的原负责人、完整契约摘要。角色名须由受信操作环境确认。 |
| `steps` | 按预算和章界选出的完整有序批次列表。每项只含 `batch`、`host`、`thread`。宿主限 `codex` 或 `antigravity`，各端绑定一个不同的已有会话 UUID。同名窗口、临时替代及跨端共用会话均不接受。 |

使用 `python -B -S -X utf8 -m packages.project-translation.route_operator --root "$root" --pin "$routePin" <操作>`。此处传路线摘要。除 `next`、`inspect` 外，标准输入给一个 UTF-8 JSON 对象。沿用[批次字段与操作顺序](#操作端与接续)和[整卷操作](#三线记录与整卷操作)。`next` 给出包含 `destination`、`transfer` 和路线摘要的建议。首批无前驱。之后核对原批次、宿主、事件、已交付段数、批准书稿、合入与成品摘要。每批单独授权 `prepare` 与 `enqueue`，每次回复只处理原工作单。缺少接收证据、前批封存或章界决定时停止。

选用 Skill 时按[可选授权流程](#可选-skill-调度)对本事件、本机、计划和指定会话重绑，`--business` 使用新业务标识。上批的授权文件和令牌不可转用。宿主须有独立的当轮加载读取器，缺证只能收存，不能凭手填 JSON 进入核验。整卷归档根含 `route.json`，不含运行令牌。重开时先保留原目录和工作单查 `next`，见[实测前提与停止条件](../../docs/P6宿主验证.md)。

## 受控候选交接

1.7.0 的 `submit` 只收既有附件的回执，原演练由测试侧准备固定稿。需要交正文时，在新根按[整卷指定路线](#整卷指定路线)另用 `python -B -S -X utf8 -m packages.project-translation.receive_draft --dest "$draft"` 建草稿。可选 Skill 参数同上。人工核包后登记、显式选择 `project-translation-receive` 1.8.0，用该摘要生成全新的项目、契约及路线。每次操作都给 `route_operator` 加 `--receive`。原默认入口、各旧单和后继沿用原协议。两包不能混选，提示词和第 5 版流程保持原样。

1. 接收端按原协议领取和确认。操作端用 `python -B -S -X utf8 -m packages.project-translation.route_operator --receive --root "$root" --pin "$routePin" permit`，从标准输入传仅含整数 `sequence` 和原 `event` 的对象。只读预览返回 `path` 和关闭的 `grant`，不会签发许可。按授权独立比对工作区、包、定义、会话、调度尝试、领取代次、本轮、指令、确认、材料、范围和预算。仅获本事件接收授权的操作方可把 `grant` 的 `enabled` 改为布尔真，以规范 UTF-8 JSON 单独保存在本机安装的 `extensions/.local05/candidate-<事件>.json`。按 `kernel03.graph.encode` 编码，无额外换行。许可目录和工作单仅供受信进程管理，不能交给执行端。纠正后撤旧许可，重新确认、核对、授权。Skill 许可和独立加载证明另核。
2. 执行端只走原 `agent` 或 MCP 的 `submit`。参数为原 `event`、本次 `token` 和 `answer`。纠正后用重新确认所得 `submit_token` 作提交令牌。`answer` 只给最新 `work` 中的 `attempt`、`batch.id` 的值（键为 `batch`）、`manifest` 和单元素数组 `rows`。元素只含 `paragraphs`、`notes`、`issues` 三个字符串数组。逐段对应 `selection`，保留注释及归属，至少一条校记。不得传路径、附件回执、批准或合入指令。正文连同外层字段一起计入响应预算，另核候选字节上限。超限停止，不拆段、不自行续批。
3. Broker 先核身份、材料和授权，持久记录 `submission_reserved` 摘要，再经同一入口重核。运行时仅在本单私有目录发布指定 `candidate-N.json`，回读并转换为旧附件契约。收到 `stored` 后停止交稿。核验、退修、审校、用户决定、写入和交付仍按原角色分开执行。收存不证明加载或批准。
4. 中断先查 `next`、原单状态和 `submission_pending`。仅在确认原轮仍有效、全部许可未撤且原稿一致时，允许原单重试相同正文。已有预约只认原摘要，已收存的相同请求在有效期内返回 `duplicate`。无预约而文件已存在、正文不同、记录缺损、权限或轮次失效时保留现场，禁止换稿、覆盖、重发和推断成功。预约期间暂停会撤销领取，须人工核清，不可用恢复或纠正绕过。完整保留工作单和日志，卷末归档本身不能还原授权。

## 修改提示词与沿用旧单

本节只在独立实验安装中操作。先完成上面的 1.0.0 登记。`$work` 和 `$event` 仅指实验副本和其中的事件。下面三种操作独立选择。

### 只纠正一张单

对已领取或已确认的单子执行 `python -m automation correct --home $work --event $event --text "本单需另核脚注编号"`。执行者用原领取令牌重新 `confirm`。纠正内容在返回的 `instruction` 字段，提交时使用新 `submit_token` 和本轮 `work` 的 `attempt`。原领取令牌可重新确认，已失去提交权。已识别的旧答复换号也会被拒绝。私下未交过的草稿及是否真正落实纠正仍须人工判断。该操作不切换版本，也不改其他工作单。

### 以后新任务使用新提示词

无须改平台源码。用编辑器把 1.0.0 清单中 `prompt` 的完整文本复制到安装区外的 UTF-8 纯文本文件，修改所需措辞。这里修改的是**扩展操作说明**。书稿副本中的译校资料另受批次摘要保护，切换扩展不会改写或替换那些文件。注意文件末尾的换行也会进入提示词。

把 `$promptFile` 设为文本文件路径，`$draft` 设为安装区外尚不存在的新目录。1.0.1 仅为这里的试验版本，已使用的版本号不能用来发布不同内容。

```powershell
python -m automation rules draft --business project-translation --from-version 1.0.0 --version 1.0.1 --prompt-file $promptFile --dest $draft
python -m automation rules diff --business project-translation --from-version 1.0.0 --source $draft
python -m automation rules inspect --source $draft
```

检查提示词全文、版本、依赖和流程差异。核实后将认可的清单摘要赋给 `$approved`，再分别安装和选用。仅安装不会切默认。长期运行的测试进程按[登记说明](../../docs/rules05.md)在无在途操作时重开。

```powershell
python -m automation rules install --source $draft --expected $approved
python -m automation rules select --business project-translation --version 1.0.1 --expected $approved
python -m automation rules history --business project-translation
```

### 查看绑定、停用或回退

| 目的 | 命令和边界 |
| --- | --- |
| 查看已排队、未建单的版本 | `python -m automation scheduler show --home $work --event $event`，看 `payload.package05` |
| 查看已建单版本 | `python -m automation rules bound --home $work --event $event`，看 `binding` 和底稿摘要。单次纠正另看确认回执 |
| 阻止新根事件 | `python -m automation rules disable --business project-translation`，整个业务停止接受新单，已有引用仍可接续 |
| 新单回到曾经选过的 1.0.0 | `python -m automation rules rollback --business project-translation --version 1.0.0 --expected $pin`，1.0.1 在途单继续按 1.0.1 |
| 撤销未用版本 | 仅对非默认且从未被引用的版本执行 `python -m automation rules remove --business project-translation --version 1.0.1 --expected $approved`。收到引用保护提示就保留版本及登记库，不能手删目录 |

### 复跑版本交错实验

```powershell
python -B -S -X utf8 -m unittest -v verification.test_translation_versions05
python -B -S -X utf8 -m verification.translation_versions05 --sample $sampleCopy --candidates $draftCopies
```

第一条只用合成数据。第二条另需上文的脱敏副本和既有 B 候选。[验证器](../../verification/translation_versions05.py)在同一临时安装中使用四个独立任务库，依次重开进程核对入队、建单与实际确认结果。输出的 `work` 为各单实际提示的协议摘要。`stable_work` 只从工作材料中剔除随机 `attempt` 后再计算，用于比较不同单子。每张单另外保留完整材料和实际请求的校验。既有 B 候选只在未纠正的旧单中收存一次。纠正用例只测试拒绝旧稿，修订后提交成功另由合成用例验证。

## 可选 Skill 调度

**只用提示词时无需操作。** 保留原安装和默认版本即可。也可以制作一份没有 Skill 的新版草稿。旧任务继续使用入队时的包和流程。需要 Skill 时先单独制作新版本，再分别决定是否选版、是否允许这一张单使用它。示例版本号只供独立实验使用。

### 制作新草稿

从工程副本根目录运行。准备一个经审阅的独立 `SKILL.md` 副本，用 `$skillCopy` 指向其绝对路径，`$approvedSkill` 填写独立核对过的原始字节 SHA-256。保留 UTF-8 空格和换行。不要传入全局技能目录、链接、原书库或安装中的版本。目标目录必须尚不存在且位于安装区外。

```powershell
python -B -S -X utf8 -m packages.project-translation.skill_draft --version 1.1.0 --dest $draft --skill-id fixture --skill-version 2.3.4 --source $skillCopy --expected $approvedSkill
python -B -S -X utf8 -m automation rules inspect --source $draft
python -B -S -X utf8 -m automation rules diff --business project-translation --from-version 1.0.0 --source $draft
```

[草稿工具](skill_draft.py)核对冻结的 1.0.0，复用其流程、配置、材料、校验和交付代码，替换草稿内的[注册入口](skill_plugin.py)。`fixture` 和 `2.3.4` 分别是本次审阅指定的 Skill 标识与版本。包内唯一来源是 `skills/candidate/<标识>/<版本>/SKILL.md`。路径、原字节摘要和入口随扩展清单冻结。工作流必须从准备进入唯一的 `candidate / formal.translate`。不支持把依赖挂到准备、核验或审批动作，也不执行关联脚本。

要制作纯提示词对照，仅传 `--version 1.1.1 --dest $plainDraft`。两个命令都只生成独立目录。按[版本操作](#以后新任务使用新提示词)复核新入口及清单，使用认可的包摘要分别安装和选用。草稿、安装、选版都不会开启单次授权。

### 给一张隔离单授权

先按原入口排队。用 `$work` 和 `$event` 指定当前副本和已排队事件。在首次投递前预览本单的授权文件。

```powershell
python -B -S -X utf8 -m automation rules skill-permit --business project-translation --home $work --event $event
```

命令只读返回 `path` 和默认关闭的 `grant`。逐项核对事件、宿主、会话、计划摘要、包摘要、含阶段和版本的来源及文件摘要。仅在该事件获明确授权后，由操作者在隔离安装的 `extensions/.local05/skill-<事件>.json` 中单独保存 `grant` 对象，将 `enabled` 设为布尔值 `true`。该目录由操作者管理，须与执行者可写的任务目录隔离。不要把此文件随材料、扩展或机器迁移。这里没有修改本机全局技能开关的步骤。

| 情况 | 行为与处理 |
| --- | --- |
| 未选择 Skill | `confirm` 无 `skill` 字段，不需要授权文件。 |
| 选用但未授权、字段不符或依赖损坏 | 建单受阻，原事件进入 `wait`。保持冻结版本。核对并恢复原件或授权后显式解除等待，继续原事件，不新排一张单。 |
| 授权有效且预算充足 | 领取只给交接视图。确认后 `work` 保持原格式，另给 `skill.text`、版本、来源和摘要。共同计入 `max_request_bytes`，超限保留原单及完整输入。 |
| 已下发后撤销权限 | 把本单的 `enabled` 改为 `false`，后续确认与新提交均会复查。已交给执行者的内容无法收回，须中止在途工作时另用暂停。 |
| 换版或纠正 | 默认版变化不重绑旧单。单次纠正须重新确认，旧尝试的加载记录无效。恢复纯提示词默认值可用前文的 1.0.0 回退命令，保留有引用的所有版本。 |

### 核对加载与收件

用 `rules bound --home $work --event $event` 或工作单状态查看确认后的 `skill.load`。下发时为 `unverified`，表示**未验证加载**。确认记录只留标识、字节数和摘要等核对信息。技能正文不会并入 `work`、候选或通知。宿主没有独立加载凭据时可以离线收存候选，不能据此转入人工复核。

可信宿主适配器可通过 Python 接口 `Broker.verify(thread, turn, skill_observer=reader)` 提供独立的加载记录。先通过原生通知、会话、轮次和候选回执检查，再调用 `reader(host, thread, turn)`。它从绑定宿主的加载日志读出并返回 [HostLoad](../../pull05/skills.py)。`fields` 必须与本次确认的元数据逐项对应，去除 `text`，增加本次 `turn`，并将 `load` 标为 `loaded`。`record` 是独立加载记录原字节，平台只留其 SHA-256。凭据来源的真实性由可信适配器负责。不能据确认回包自行拼造凭据。CLI、MCP 提交和候选文本均不提供凭据入口。当前没有接入真实加载日志读取器。

### 离线复核可选调度

```powershell
python -B -S -X utf8 -m unittest -v verification.test_translation_skills05
python -B -S -X utf8 -m verification.translation_skills05 --sample $sampleCopy
```

[合成测试](../../verification/test_translation_skills05.py)只使用临时安装和占位文本。其中一项以合成会话记录验证加载凭据、拒绝和重开，止于待人工复核。第二条命令只读上文指定的脱敏副本，分别比较排队旧单、已确认旧单、选用 Skill 的新单及纯提示词新版。每张单只领取一次并重开确认，不给历史候选补写 Skill 经历。缺少合格副本时只运行第一条。

## 同一会话连续多批

从工程副本根目录运行。第一条输出两个独立的合成实验结果，第二条还覆盖拒绝和故障。无需宿主、账号、书稿或外部服务。

```powershell
python -B -S -X utf8 -m verification.translation_series05
python -B -S -X utf8 -m unittest -v verification.test_translation_series05
```

[验证器](../../verification/translation_series05.py)用独立安装、真实调度库和合成会话记录，分别在 Codex 和反重力协议下各跑三批。每条链只登记一个会话。合成候选、模拟审批和副本台账都随临时目录清理。只允许对这些夹具模拟决定。真实稿件仍须由用户单独复核、批准。

### 显式选择

在隔离安装外指定一个尚不存在的 `$draft`。从已核对的 1.0.0 制作独立草稿。

```powershell
python -B -S -X utf8 -m packages.project-translation.skill_draft --same-session --version 1.2.0 --dest $draft
python -B -S -X utf8 -m automation rules inspect --source $draft
```

1.2.0 仅为示例。按[版本操作](#修改提示词与沿用旧单)核对摘要、安装、选版。草稿复用原材料解析、校验器、流程和[可选阶段入口](skill_plugin.py)。[连续入口](series_plugin.py)为每批增加独立目录和前文核对。无 Skill 时仍用纯提示词。选择带 Skill 的版本仍需逐事件授权，不能把首批许可传给后继。

用 [definition.json](definition.json) 的字段构造新计划。完整可执行示例见验证器的 `Series`。保留原有预算和流程，按下表设置。

| 字段 | 要求 |
| --- | --- |
| `same_session` | 填入核对过的连续扩展清单完整摘要。只对这份定义生效。新根任务要求当前选版匹配。 |
| `native`、`events` | 显式设置 `true` 和 `["manual", "result"]`。首批用人工事件，后继由前序结果驱动。 |
| `allowed_hosts` | 只列一个宿主。它在本机仅可有一个已登记测试会话，绑定到本副本工作区。 |
| `sequence` | 至少两项。每项含相同的 `host` 及该批独立的 `scope`，同一章节按段号连续，不得交错或重叠。 |
| `scope` | 与首批完全一致。每批仍为单项列表，含批次标识 `batch` 和该批 `batch.json` 原字节 `sha256`。 |

未选用连续契约的旧版仍拒绝这类计划。原 `edition` 仍要求两批、两名不同宿主。停用或回退默认版只影响新根事件。已经排队的连续任务沿用原定义、流程和执行包，不能通过单张根事件换版来更换整条链。

### 材料与恢复

1. 每批在工作区的 `batches/<批次标识>/` 独立保存 `batch.json`、`work.md` 和材料子目录。各批书稿的章节前文均从**首批开始前**的同一断点取值，底本游标指向该批起页。无需预填待译段落。候选只能在本批建单和确认之后放入本批目录。保留前批原件供审计。
2. 每次在投递前，用登记上下文中的 `adapter, definition, parent = relay.sequence_inputs(home, event)` 取得本批冻结版本及已核验前序。调用 `adapter.reading_for(home, definition, parent)`，把返回的每组原始字节放入本批 `reading/<名称>.txt`。已有附件须逐字节核对。验证器演示了这一步。正式接口只读材料，不自动写附件。未准备好时保留当前事件。
3. 后继在内存中从断点补入已合入的段落，核对书稿来源、早期完整前文摘要、紧邻前批的候选和有序段落摘要。确认时核对 `last_effect` 等于前批合入回执、`previous_executor` 为原宿主。以本批 `work` 中的 `attachments` 和 `candidate` 相对路径为准。材料或回执不符时停止核对，不覆盖前批文件。
4. 收存候选后仍须独立核验原窗、完成明确审批、合入副本台账。仅在合入后，`relay.finish` 才能生成定义内唯一的下一批。驳回后停止，末批无后继。重开时从首事件查看 `bridge.trace`，按已有事件继续。已合入但未排后继时可对原事件重试结案，重复结案返回同一后继。不得另建根单、改派或代为批准。

验证范围限于离线协议与隔离台账。未写回正式书稿或推进正式游标，未验证真实原窗、实际加载 Skill 或译文质量。

### 在途暂停、纠正与恢复

在隔离工程根目录执行。两条命令自行建立临时安装、合成会话和测试库，不接收业务路径或会话参数。

```powershell
python -B -S -X utf8 -m verification.translation_recovery05
python -B -S -X utf8 -m unittest -v verification.test_translation_recovery05
```

[验证器](../../verification/translation_recovery05.py)在第二批分别模拟 Codex 的中断记录与回调、反重力的用户取消回调。每次重开都核对原事件、版本和会话。首次暂停后将临时默认版回退到 1.0.0，连续任务仍用建单时冻结的 1.2.0。控制操作见[单次纠正规则](../../docs/revision05.md#纠正一张在途工作单)。

| 停点 | 恢复条件与可见结果 |
| --- | --- |
| 已确认，尚未收存 | 纠正后原提交许可失效，须重新确认。已识别的旧稿换用新编号仍被拒绝。暂停撤销领取和提交许可。显式恢复后使用原事件重新领取，在新一代确认同一份纠正材料和前批交接。 |
| 已收存 | 只核验原轮次和候选，不再领取、纠正或改派。重开后再手动暂停、恢复，或迟到的同轮停止信号，都不会产生新一轮投递。 |
| 证据不全 | 已中断但工具回执缺失或不匹配时返回 `retained_unverified`，保留原候选，禁止重发。仅手动暂停且本轮仍未结束时返回 `pending_or_unmatched`。前一代的中断不能代替本轮凭据。 |

正常路径输出两条 `simulated=true` 的摘要。每条链的 `claims` 为 `[1,2,1]`，第三批的 `prefix` 与未中断对照相同。核验、模拟决定、合入和结案逐步进行，每批只收存一次。只有前批获得明确批准并已合入副本台账，才允许结案生成唯一后继。反例由[专项测试](../../verification/test_translation_recovery05.py)检查，均不进入模拟审批。

### 异常退出后的对账

从工程副本根目录运行。验证器只接受自建临时安装、合成稿和模拟会话，不连接真实宿主。

```powershell
python -B -S -X utf8 -m verification.translation_crash05
python -B -S -X utf8 -m unittest -v verification.test_translation_crash05
```

[验证器](../../verification/translation_crash05.py)在第二批的八个位置让独立子进程以退出码 73 立即结束，父进程要求没有输出或错误信息，再由新进程重开原库。第一条命令覆盖领取时内核已登记执行、许可尚未返回的情况。[完整测试](../../verification/test_translation_crash05.py)另验通知已登记却丢失回包、领取已占位但未登记执行、会话结束未收件，以及未对账就先手动暂停。Codex 和反重力协议各自只绑定一个模拟会话。

| 重开时观察到的停点 | 处理方式 |
| --- | --- |
| 本地收件箱已有回执，调度仍为 `uncertain` | 以同一事件和调度尝试核对本地回执，只补投递确认。 |
| 通知结果不明、领取未完成，或会话结束未收件 | 保留事件，禁止自动重发。核对原会话、执行记录和成果位置。无法确认时继续等待。只有确认可以继续且获得授权，才暂停原单并说明依据、显式恢复。恢复文字会传给执行者，不能包含凭据。 |
| 模型回执已收，或本地核验动作已登记 | 重新核对冻结计划、前序、原轮次和唯一候选回执。只补尚未完成的核验步骤。排队指令变化或回执冲突时停止。 |
| 待审状态已落库，回包丢失 | 重查仍为 `review`。必须等独立审批。核验通过不会自动批准。 |
| 合入事务未提交 | 数据库回滚。复核原批准、候选和台账，再以同一事件及候选重试合入。 |
| 合入已提交或结案回包丢失 | 重试合入返回 `duplicate` 和原回执。结案核对已批准候选、台账及回执，重复调用只返回原后继。冲突时原地对账。 |

每条合成链应返回 `status=complete`，三批通知次数为 `[1,2,1]`。中间一批只有在模拟操作员核实未交付成果并显式恢复后才开第二代。每批只收存、核验、模拟决定和合入一次。后继从前批已合入段落接续。测试还会在独立库暂时改变排队指令或台账候选摘要，验证拒绝后再还原夹具。不要在业务库中操作这些字段。

本验证只覆盖本机进程异常退出和回包丢失。真实断电、真实宿主在线状态及外部写入结果需要各自的证据。

## 指定换端的计划与交接

只在批次之间换端。用户在创建根任务前指定每批的宿主、会话与材料。审批前、已批未合入、驳回或在途暂停时，都不能将本批转给另一端。无需两个宿主同时在线。

### 离线复核

在工程副本根目录执行。命令只创建临时安装、合成材料、会话记录与副本台账。

```powershell
python -B -S -X utf8 -m verification.translation_handoff05
python -B -S -X utf8 -m unittest -v verification.test_translation_handoff05
```

[验证器](../../verification/translation_handoff05.py)从两个方向各跑三批，在每次交接后重开进程。观察 `hosts` 的顺序、`claims` 的三个 1、三个不同的 `receipts` 及与单端相同的 `prefixes`。反重力起始的链使用合成 Skill，逐单拒绝缺失授权、照搬的旧授权和不匹配的加载凭据。[专项测试](../../verification/test_translation_handoff05.py)另验先同端两批再换端、错误路由、失效绑定、驳回和恢复改派。合成凭据只在该临时验证器内使用。未验证真实原窗、真实加载或译文质量。

### 新建换端计划

在安装区外指定尚不存在的 `$draft`。1.3.0 是示例草稿版本，制作和检查不会安装、选用或派发。

```powershell
python -B -S -X utf8 -m packages.project-translation.skill_draft --host-handoff --version 1.3.0 --dest $draft
python -B -S -X utf8 -m automation rules inspect --source $draft
```

按[版本操作](#修改提示词与沿用旧单)核准清单、安装并选版。在 [definition.json](definition.json) 基础上保留限额和流程，使用下表的字段。可运行的合成示例见验证器中的 `Handoff`。

| 字段 | 约束 |
| --- | --- |
| `host_handoff` | 已核准的换端扩展完整清单摘要。与 `same_session` 互斥。新根任务须匹配当前选版。 |
| `native`、`events` | `true`，事件须包含获准的根触发和 `result`。示例用 `["manual","result"]`。 |
| `allowed_hosts` | 只列计划实际使用的宿主。示例用 `["codex","antigravity"]`。 |
| `sequence` | 至少两批，至少一次换端。每项只含 `host`、`thread`、`scope`。会话用完整小写 UUID，须唯一归属于指定宿主且登记在本副本工作区。相邻同端批次必须用同一会话。 |
| `scope` | 与首批完全相同。各批用独立的批次标识、清单摘要，须在同一章节内按段号连续。 |

例如，用户指定前三批分别由 Codex 会话甲、反重力会话乙、Codex 会话甲执行。即使乙离线、甲仍在线，第二批也只能等乙。相同宿主另有已登记会话时，仍按计划中的完整标识选择。目标归属不清时先核对登记，不能猜测或新建会话。

### 交接与回退

1. 根任务只允许首批的宿主与会话。入队时冻结完整计划、路由、流程和执行包。按[材料与恢复](#材料与恢复)准备本批附件。调度时目标离线、忙碌或路由无法核实时保留原单，不作替代派发。
2. 前批经原生凭据核验、明确批准、合入副本台账后，`relay.finish` 才能创建唯一的下一事件。不得传入 `next_target`。重试结案复用原后继。用 `bridge.trace` 从首事件核对宿主、会话标识前缀、候选与回执。
3. 下一端重新领取，用前批执行者、批次和合入回执确认交接。重建前文时核对来源、段落与候选摘要。前批的指令、领取令牌、原窗凭据和单次许可均不传递。使用 Skill 时，按[可选 Skill 调度](#可选-skill-调度)为每个事件独立授权，并核对本端本轮的加载记录。
4. 要恢复原默认版，保留仍被引用的执行包并按版本操作回退。已排队的任务按冻结版本继续。不得通过单事件迁移或暂停恢复改派。旧单批、`same_session` 和原双宿主两批定义均无需改写。

## 换端交界处的对账与恢复

在工程副本根目录运行以下命令。只使用临时安装、合成会话和隔离台账。第一条双向运行三批，第二条另测通知回包丢失、领取占位时退出、单独收存中断、缺失或冲突的工具回执。

```powershell
python -B -S -X utf8 -m verification.translation_handoff_recovery05
python -B -S -X utf8 -m unittest -v verification.test_translation_handoff_recovery05
```

[验证器](../../verification/translation_handoff_recovery05.py)让受限子进程在指定位置以退出码 73 结束。父进程确认没有回包，再由新进程重开原库。每次先按首事件查 `bridge.trace`，核对原定义、执行包、宿主、会话、调度尝试、代次和前批合入回执。定义换版、默认扩展回退和重启均不改变指定的接收端。

| 中断位置 | 继续条件和处理 |
| --- | --- |
| 交出端已合入，结案尚未开始 | 重新核对批准的候选和原合入回执。用原事件重试结案，重复合入只返回 `duplicate`。 |
| 已写入后继，结案事务未提交 | 事务回滚。队列仍只有原事件，副本成果仍只有一份。用原决定继续结案。 |
| 结案已提交，返回前退出 | 核对已保存决定与实际后继的事件键、触发来源、父事件、目标和完整载荷。一致时复用同一后继，冲突时停止。 |
| 接收端本地收件箱已落库，调度仍为 `uncertain` | 按原尝试核对唯一的本地回执、调度占用、交出端记录和接收端绑定。只补确认。没有收件回执不得记为 `delivered`，已有工作单不得记为 `not_sent`。 |
| 通知结果未知、领取占位或模型动作已登记 | 等待对账，不能自动重发。确认未交付成果并明确恢复后，沿用原事件、原调度尝试和原目标，仅开新代次，重新领取和确认。 |
| 候选已收存，独立核验尚未完成 | 继续核验原轮次和工具回执。停止撤销旧许可，恢复不增加代次。缺回执或候选不符时返回 `retained_unverified`，保留原候选和占用，不合入、不派后继。 |

主验证预期 `notifications` 与 `claims` 均为 `[1,2,1]`。第二批仅在主动恢复后重新通知，模型动作只登记一次。[专项测试](../../verification/test_translation_handoff_recovery05.py)中仅收存后中断的链为 `[1,1,1]`。完成时每条链有三个事件、三次调度尝试、三份唯一合入回执，无遗留占用。反向主验证另用合成 Skill 核对本事件授权和本代次的加载记录。

测试只在合成夹具中模拟复核决定和宿主工具回包，不从台账拼造加载凭据。未验证真实断电、原窗、跨设备迁移、真实人工批准或正式交付。
