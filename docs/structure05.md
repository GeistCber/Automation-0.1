# Automation 0.5 运行依赖与兼容边界

Automation 0.5 延续 **Python、SQLite 和模块化单体**。本页记录实际代码位置、依赖和兼容限制。[纲领第 4 章](开发纲领.md#第四章-系统架构与职责边界)规定职责方向。已有目录和接口保留，按翻译需求逐项调整。

从[统一工作区](../AutomationKernel.code-workspace)的默认离线入口启动。日常脚本使用 `python -m automation`。[开发索引](development.md#按改动找代码)按行为列出代码对应的验证方法。

## 当前依赖

| 责任 | 维护位置 | 保留原因 |
| --- | --- | --- |
| 控制和命令入口 | [automation](../automation) 内的 [arguments.py](../automation/arguments.py)、[cli.py](../automation/cli.py)、[commands.py](../automation/commands.py) | 新命令和 [automation05.py](../automation05.py) 共用参数、路由和命令实现，保持退出码和 JSON 输出。 |
| 早期实例、断点与唤醒 | [kernel](../kernel) | [main.py](../main.py)、[watch.py](../watch.py) 和 [历史核验](../jobs/review03.py) 还在读这套状态和回执。 |
| 流程图和单步执行 | [kernel03](../kernel03) | 译校、动作宿主和工作单都用到流程、摘要或运行库。 |
| 动作定义与调用 | [actions04](../actions04) 和 [动作包](../extensions/actions04) | [译校适配器](../jobs/edition/adapter.py)使用动作描述。动作包的清单固定了执行脚本。 |
| 计划、事件和持久调度 | [plan](../pull05/plan.py)、[queued_flow](../pull05/queued_flow.py)、[events](../pull05/events.py)、[scheduler](../pull05/scheduler.py) | 保留计划和流程快照、事件键、调度尝试、占用与决定。SQLite 中的调度记录与工作单分开持久化。 |
| 工作单、授权与恢复 | [relay](../pull05/relay.py)、[broker](../pull05/broker.py)、[ownership](../pull05/ownership.py)、[correction](../pull05/correction.py)、[transfer](../pull05/transfer.py) | 调度交给工作单，按代次校验领取、确认、纠正和提交。独立决定后核对副本成果、回执及后继。受限快照只覆盖[指定旧业务](transfer05.md)。 |
| 宿主通信和取证 | [adapters](../adapters)、[bridge](../pull05/bridge.py)、[native_proof](../pull05/native_proof.py)、[hook](../pull05/hook.py)、[MCP](../pull05/mcp.py) | 保留原生通知、工具协议、目标与轮次核验、停止信号和原始记录引用。宿主专属处理仍分布在多个模块。 |
| 翻译项目配置和历史业务 | [历史配置](../config/translation)、[定义样例](../extensions/business05)、[注册表](../jobs/registry.py)、[旧译校](../jobs/edition)与[双语核校](../jobs/translation.py) | 保留三线业务依据、原项目对照、旧任务及领取路径。盘点样例继续作为离线演示和回归对照。 |
| 独立译校包 | [project-translation](../packages/project-translation/README.md)、[同端入口](../packages/project-translation/series_plugin.py)、[换端入口](../packages/project-translation/handoff_plugin.py) | 保留 1.0.0 单批及按版本选择的可选 Skill、同端多批和指定换端。两种连续入口共用同章连续段号检查。 |
| 正式单批 | [操作入口](../jobs/edition/formal.py)、[正式包](../packages/project-translation/formal_plugin.py)、[审校与写入](../packages/project-translation/formal_review.py)、[交付](../packages/project-translation/formal_delivery.py)、[校样模板](../packages/project-translation/formal_template.py) | 另用 `project-translation-formal`。旧包没有输出接口，注册表禁止跨版本扩大接口。新包复用单批材料、提交结构和同批占用键，通过 `Job.output` 复查批准、合入和交付，保持原领取路径和权限。 |
| 翻译项目只读预览 | [业务进度](../jobs/edition/preview.py)、[副本读取](../jobs/edition/preview_files.py)、[工作单对账](../jobs/edition/preview_orders.py) | 命令在扩展登记前分流。只在静止副本读取文件和只读 SQLite，复用运行日志核验、纠正与路由检查。不开启 Broker、调度器、收件箱写连接或扩展加载。 |
| 扩展的文件和版本 | [文件规则](../automation/releases/files.py)、[草稿](../automation/releases/draft.py)、[登记库](../automation/catalog.py)、[执行绑定](../automation/plugins.py) | 文件规则单独导入时不打开登记库或加载插件。草稿沿用 `automation.draft.create` 旧入口。登记、恢复和版本保留的事务归登记库。 |
| 验证与兼容 | [verification](../verification)、[旧版文档](history)及工作区启动脚本 | 测试工具和夹具单独维护。正式模块不能依赖验证工具。 |

工作区的六个启动配置分别调用 `automation05.py`、`automation05.py exercise`、`automation04.py`、`automation03.py`、`main.py` 和 `main.py rules-demo`。保留这些脚本才能兼顾当前工作区、历史实例及外部调用。新增功能按职责就近放置。移动带编号的包前先核对导入、外部命令、离线打包清单和持久绑定。

## 现有实现和拆分方向

执行从命令入口进入计划和调度。调度经 `relay` 关联工作单，`Broker` 借助流程图、注册的执行包及其适配器检查材料、授权和候选。原生端经桥接和回执核验提供事实。人工决定、副本合入、调度结案分步进行。核对[三条业务线配置](../config/translation/translation.json)时，须另看[当前可执行流程](../packages/project-translation/1.0.0/workflow.json)的终态。

| 已有实现 | 后续拆分方向与保留条件 |
| --- | --- |
| [历史对照](../jobs/edition/compare.py)含固定书名、底本、辅助稿和术语。[材料](../packages/project-translation/1.0.0/materials.py)与[候选](../packages/project-translation/1.0.0/candidate.py)含正文语言和校记要求。 | 保留旧样本和原校验。随换书需求分开通用定位与对齐、模板专用旁证和各书实例数据。结构检查与语义审校分开留证。 |
| [任务计划](../pull05/plan.py)仍核对具体宿主名，[工作单](../pull05/broker.py)仍识别 Codex 与反重力的停止信号。 | 逐步由适配器解释宿主事件并保留原始凭据。内核继续核对身份、轮次、代次和撤权，先对照原行为再拆分。 |
| 前文按冻结计划和前批回执重建，副本合入保存候选及回执。[历史交付对照](chapter05.md)另有镜像和成品范围。 | 项目记忆、原文选批、正式写入及成品回读按[开发路线](开发路线.md)分别验证。保留旧单的合入与后继条件。全量目录迁移暂缓。 |

### 正式单批的写入边界

一批可以有多张工作单，退修后须保留原单。新稿通过手动事件进入同一冻结计划，附前稿、审校记录和原事件。操作端和执行端分开，模型工具不能签发决定、写书稿或编译。原生核验仍须经过 `bridge`。离线演练只在一次性安装中模拟其证据。

`ownership.merge` 在工作单与附加停止库的同一事务里写入唯一回执和 `formal_editions` 的完整稿、游标、批准对象及台账。该表只在新包获准合入时创建。文件系统不参与 SQLite 事务，提交后按原件逐一写出到副本，已有文件只核对字节。每件成品回读后才单记回执。调度结案再通过 `check_written` 检查实际成果和交接。缺证或内容冲突时停在原事件。具体恢复方法见[正式单批与交付](../packages/project-translation/README.md#正式单批与交付)。

### 跨章接续与回读

- [操作入口](../jobs/edition/volume.py)在 `volume` 命令下按卷摘要绑定独立扩展。新包在[草稿组装](../packages/project-translation/volume_draft.py)时核对 1.4.0 的完整摘要，保留原审核、领取、提交与唯一合入机制。旧定义、协议、运行时兼容表和安装默认值不变。
- [原文模块](../packages/project-translation/volume_source.py)按章、段和页片还原语义单元。[接续核验](../packages/project-translation/volume_chain.py)从首批按序核对工作单、停止库、调度库、原决定和文件，重建已交付前缀。下一批绑定此前全部登记和章界复核的摘要。与 1.4.0 的单批断点分别读取。
- [卷适配器](../packages/project-translation/volume_plugin.py)为每批建立独立工作区。继承原异步领取路径。审校时将当前章放在临时底稿的第一项。[交付模块](../packages/project-translation/volume_delivery.py)按原目录恢复顺序，写入并验证累计书稿。[增量模板](../packages/project-translation/volume_template.py)只输出有译文的章，保留章内段号与行内注，章节表另给全卷累计位置。
- 各批使用原有 SQLite 事务。跨批登记不属于同一事务。卷根预留文件和事件回执用于查出工作区丢失、调度库回退或不完整发布。缺证时保留现场。仅验证同一操作者逐次重开。见[跨页与跨章选批](../packages/project-translation/README.md#跨页与跨章选批)。

### 整卷结案与分线证据

- `book` 经同一操作入口绑定[整卷包](../packages/project-translation/final_draft.py)。生成时核对 1.5.0 摘要。[整卷适配器](../packages/project-translation/final_plugin.py)复用逐批接续，在新根固定结案契约、规则版本和角色。后批语境另核术语依据及获批修订，沿用原预算。
- [正式链复核](../packages/project-translation/final_evidence.py)按原文顺序重查工作单、退修决定、候选、交付、章界与覆盖。[分线记录](../packages/project-translation/final_tracks.py)按独立范围校验辅助稿、分章和页码索引，以及核校报告中的原文与译文证据。两者均不能修改正式稿。
- [整卷交付](../packages/project-translation/final_archive.py)逐项回读 [DOCX](../packages/project-translation/final_docx.py)、[PDF](../packages/project-translation/final_pdf.py)、[EPUB 3](../packages/project-translation/final_epub.py) 和交接。成品与三线依据共同确定批准目标。归档后逐件比对，最后写结案回执。回执只记录当时结果，重开时仍要检查原库、原件与授权。

### 预先指定整卷路线

[1.7.0 草稿](../packages/project-translation/route_draft.py)先核对 1.6.0 原摘要，只在新包中增加路线归档、指定会话与可选 Skill。[路线模块](../packages/project-translation/route_plugin.py)对照原文章段与项目契约计算每批目的地。每批各用一个工作区和调度库。业务前缀由封存回执、章界决定及获批记忆连接。调度事件仍为独立的手动根，不能从批序推造调度后继。

[受信操作端](../packages/project-translation/route_operator.py)只接受显式路线摘要和项目根。原生记录、许可和停止仍沿用 pull05。离线演练中的模拟加载读取器和合成决定只在验证工具内提供。工具不增加内核指令或启动选项。核对方法见[两种只读检查](P6宿主验证.md#两种只读检查)。

## 调度查询的事务边界

- [调度器](../pull05/scheduler.py)持有本地占用和在线状态查询。桥接和执行进程用 `local_event(target)` 找当前本地工作单。即使已投递或暂停，工作单也可能继续占用该位置。不能按未读消息筛选，也不能取走外部投递占用的工作单。
- 普通读取使用 `read_presence(target)`。这是一次快照。[桥接](../pull05/bridge.py)在每处交付前调用 `is_online` 检查有效期，到期时拒绝投递。调度预留仍按调用方提供的时间区分忙碌和离线。
- `take` 和 `consume` 已在工作单事务中。它们将原连接传给 `attached_online`，从已附加的调度库查询。查询不打开第二个连接、不提交事务。工作单写入和许可校验仍由 [Broker](../pull05/broker.py)负责。
- [运行兼容表](../pull05/runtime_compat.py)只接受完整匹配的既有代码清单。由于桥接开始依赖调度查询，核验同时覆盖桥接和调度代码。发布清单与固定提示词保持原样。实现不匹配应保留原单并查清版本，禁止按现场文件重新生成信任摘要。
- 可选调度将定义解析、派单、确认计量、收件及[阶段依赖检查](../pull05/skills.py)作为一组校验。旧版只声明文件摘要时仍仅核对依赖。只有扩展明确声明本次请求的 Skill 且安装区存在匹配的单次授权，确认才会单独下发内容。旧运行环境缺少新增模块，不能用它接管已选 Skill 的任务。

## 验证和回退

跨版本接续按[运行验证](development.md#运行验证)对照旧入口、新程序与同一输入。发生不一致时按[回退与对账](development.md#回退与对账)配对完整代码和一致快照。直接用旧程序接管升级后的活动库仍需单独验证。
