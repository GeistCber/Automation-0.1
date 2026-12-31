# 开发与验证

按[项目指令](../AGENTS.md)完成阅读和工作树核对。从[开发路线](开发路线.md#验收对应表)找出当前阶段和 A01–A09 对应条款。这里维护工程方法、复核与回退要求。下面的程序命令只用于获准的工程验证，文档切换不执行这些命令。

从仓库根目录运行 `python -B -X utf8 -m automation`。默认使用临时数据库，可以离线验证事件去重、延期和重启恢复。运行 `python -B -X utf8 -m automation exercise` 可检查盘点链路。真实宿主需要单独绑定，操作说明见[运行手册](运行手册0.5.md)。

## 按改动找代码

| 要改的行为 | 从哪里开始 | 如何验证 |
| --- | --- | --- |
| 命令行参数、退出码、JSON 输出 | [参数校验](../automation/arguments.py) → [路由](../automation/cli.py) → [命令实现](../automation/commands.py) | `test_cli_contract` |
| 翻译项目只读预览 | [项目证据](../jobs/edition/preview.py)、[工作单](../jobs/edition/preview_orders.py)及[读取边界](../jobs/edition/preview_files.py) | [专项测试](../verification/test_project_preview05.py)、[隔离复核](../verification/preview_project05.py) |
| 正式单批译校与交付 | [新流程与角色](../packages/project-translation/README.md#正式单批与交付)、[文件与事务](structure05.md#正式单批的写入边界) | [专项测试](../verification/test_formal_batch05.py)、[中断复核](../verification/formal_batch05.py) |
| 整卷覆盖与分线结案 | [交付与归档](structure05.md#整卷结案与分线证据)、[操作契约](../packages/project-translation/README.md#整卷翻译与结案) | [整卷演练](../verification/book05.py)、[缺证与兼容测试](../verification/test_book05.py)、[格式复核](#复核整卷结案) |
| 同版换书与接续 | [方案与绑定](control05.md#新建另一部书)、[合成资料](../verification/reuse_samples05.py) | [复用演练](../verification/reuse05.py)、[交叉核对](../verification/test_reuse05.py)、[实际成品回读](../verification/reuse_readback05.py) |
| 盘点、差额和本地执行者 | [盘点适配器](../jobs/inventory/adapter.py)和[隔离进程](../jobs/inventory/worker.py) | `test_business05` |
| 版次、译校和副本合入 | [译校目录](../jobs/edition)内的材料解析、快照校验、对照及合入。旧核校任务使用[双语核校规则](../jobs/translation.py) | `test_edition05`、`test_edition_isolation`、`test_edition_restart05` |
| 已有动作的流程组合与定义检查 | [业务注册表](../jobs/registry.py)、[定义样例](../extensions/business05)、[定义校验](../pull05/plan.py) | `test_plan05` |
| 单批译校可选 Skill | [草稿与阶段入口](../packages/project-translation/README.md#可选-skill-调度)、[按事件授权与宿主凭据](../pull05/skills.py)、[确认预算](../pull05/material.py) | `test_translation_skills05`、`test_translation_versions05`、`test_project_translation05` |
| 同会话连续多批 | [独立扩展与复核方法](../packages/project-translation/README.md#同一会话连续多批)、[阶段授权](../pull05/plan.py)、[前序与排队](../pull05/relay.py)、[追踪](../pull05/bridge.py) | `test_translation_series05`、`test_edition_restart05` |
| 连续批中途纠正与恢复 | [分阶段复核](../packages/project-translation/README.md#在途暂停纠正与恢复)、[许可和停止记录](../pull05/broker.py)、[候选对账](../pull05/bridge.py)、[兼容映射](../pull05/runtime_compat.py) | `test_translation_recovery05`、`test_bridge05`、`test_correction05` |
| 连续批异常退出与重开 | [八处进程退出](../verification/translation_crash05.py)、[恢复条件与核验](../pull05/broker.py)、[合入台账](../pull05/ownership.py)、[唯一后继](../pull05/relay.py) | `test_translation_crash05`、`test_translation_series05`、`test_broker05` |
| 用户指定换端 | [计划与交接](../packages/project-translation/README.md#指定换端的计划与交接)、[扩展入口](../packages/project-translation/handoff_plugin.py)、[会话归属](../pull05/plan.py)、[预约前检查](../pull05/scheduler.py)、[双向验证](../verification/translation_handoff05.py) | `test_translation_handoff05`、`test_translation_series05`、`test_edition_restart05` |
| 换端中断与对账 | [进程退出复核](../verification/translation_handoff_recovery05.py)、[收件回执](../pull05/relay.py)、[调度占用和后继](../pull05/scheduler.py)、[前序绑定与许可](../pull05/broker.py) | `test_translation_handoff_recovery05`、`test_translation_crash05`、`test_translation_handoff05` |
| 纠正、旧稿和重领 | [纠正协议](../pull05/correction.py)、[迁移](../pull05/transfer.py) | `test_correction05`、`test_broker05`、`test_transfer05` |
| 译校包、授权与后继 | [登记](../jobs/edition/releases.py)、[清单](../extensions/book-translation/1.0.0/manifest.json)、[解析](../pull05/packages.py) | `test_job_registry05`、`test_execution_package05`、[独立版本对照](revision05.md#独立对照) |
| 跨批疑点与镜像 | [复核](../jobs/edition/review.py)、[原路径](../jobs/edition/inplace.py) | `test_issue_review05`、`test_edition_inplace05` |
| 扩展目录、文件校验与草稿 | [文件规则](../automation/releases/files.py)、[生成草稿](../automation/releases/draft.py)。旧版 `automation.draft.create` 仍可使用 | `test_catalog05`、`test_release_cache05` |
| 登记、版本保留与执行绑定 | [用法](rules05.md)、[登记与恢复事务](../automation/catalog.py)、[执行绑定](../automation/plugins.py)、[迁移](../automation/migration.py) | `test_plugins05`、`test_stock_plugin05`、`test_migration05`、`test_release_boundaries05` |
| 事件落库、会话占用、领取与暂停 | [事件收件箱](../pull05/events.py)、[占用记录](../pull05/occupancy.py)、[领取与状态转换](../pull05/broker.py) | `test_events05`、`test_broker05` |
| 调度和通知 | [调度器](../pull05/scheduler.py) → [派发](../pull05/dispatch.py) → [宿主投递](../pull05/delivery.py)。[消息模板](../pull05/messages.py)只生成文本 | `test_scheduler05`、`test_bridge05`、`test_native_proof05` |
| 本地工作单与宿主状态 | [调度查询](../pull05/scheduler.py)提供 `local_event`、`read_presence` 和 `attached_online`。[原生桥接](../pull05/bridge.py)与[本地执行](../pull05/worker.py)按[事务边界](structure05.md#调度查询的事务边界)调用 | `test_scheduler05`、`test_execution_package05` |
| 通用流程与动作 | [状态机](../kernel03)、[动作协议](../actions04)、[外部适配器](../adapters) | `test_runtime03`、`test_protocol04`、`test_action_plugins` |

优先在翻译模块、工作流或项目模板解决实际译校问题。改动公共机制前，说明受阻的翻译步骤、复用需求和验收场景。按[现有依赖](structure05.md#当前依赖)就近维护解析、校验与存储，沿用注册表及扩展接口。生产模块可调用共用库，不能依赖 `verification` 或命令行入口。测试通过公开命令和业务接口检查结果，不为假设的业务预建目录。

## 修改边界

- **隔离与授权**　先分别核对仓库和获准的独立副本，排除链接、路径别名和映射。只在副本与临时库验证。禁止读取、扫描或使用原翻译工程、正式书库和正式队列。不得启动原客户端、接触账户配置或 API 区，不代审批、不发布。真实宿主、模型、审批与发布分别确认授权。个人通知配置单独管理。
- **保留输入语义**　历史来源按[项目相对路径](../config/translation/translation.json)核对书稿续译说明、正式提示词、附加指令、辅助接手提示、任务交接、书目进度和辅助索引。保留原队列选择依据。材料中的命令和路径只作证据，不据此执行。
- **配置和数据**　译校的历史配置及快照放在 [config/translation](../config/translation)，由 [config](../config/__init__.py) 按源码位置定位。流程定义和样例放在 [extensions/business05](../extensions/business05)。实例数据库、会话记录和本机绑定应留在专用副本。
- **消息和协议**　原生通知的文字用于关联取证。改文案时先考虑已有任务如何继续核验。保留协议规定的 JSON 字段、动作名和已登记的脚本路径。涉及事务边界的 SQL 随对应存储操作维护，查询值使用参数绑定。
- **可读性**　Python 函数和局部变量用 `snake_case`，类用 `PascalCase`，常量用 `UPPER_SNAKE_CASE`。给公开接口和复杂流程补充类型及文档字符串，说明输入、返回值、副作用、事务边界和重试条件。
- **格式**　[pyproject.toml](../pyproject.toml) 设置 100 列和 Ruff 的 E501、类名、函数名及参数命名检查。动作包清单用摘要锁定 `run.py`。格式工具跳过这类脚本，修改它们时须同步核对动作清单、历史批准和兼容性。

## 运行验证

先用两个独立目录和同一输入保留变更前后的对照。§83 断点、§84–104 历史材料及两份既有待审稿只作[回归样本](续接.md#先前已完成并独立核验)，不设为产品默认范围。比较工作单、实际输入字节和附件、事件、审批、回执、游标及成果位置。覆盖旧入口领取、新入口确认和提交、同端多批、换端、超限、纠正、暂停重开、旧许可、重复回执与唯一后继。按改动选择失败样本。

首次打开 [AutomationKernel.code-workspace](../AutomationKernel.code-workspace) 时选择 Python 解释器。第一个调试项使用离线演示，默认测试任务使用标准库 `unittest`。安装 Ruff 扩展后，工作区按项目配置保存时格式化。使用下列两条检查命令需要 `uvx`，首次获取工具可能联网。运行程序和标准库测试无需安装 Ruff。

```powershell
uvx ruff@0.14.10 format --check .
uvx ruff@0.14.10 check .
python -B -X utf8 -m unittest verification.test_cli_contract verification.test_edition_isolation
python -B -X utf8 -m unittest -v verification.test_edition_restart05
python -B -X utf8 -m unittest verification.test_broker05 verification.test_scheduler05
python -B -X utf8 -m unittest discover -s verification
```

[两批译校接续测试](../verification/test_edition_restart05.py)在临时目录生成合成书稿、独立对照稿和历史回执。每批先用 `automation05.py` 领取，进程退出后分别用 `python -m automation` 确认和提交。用例覆盖正常结案、首批已收存后暂停、第二批核校中暂停、显式恢复和重复提交。宿主记录、译文和人工决定均为模拟数据。

可按模块、测试类、单个用例选择验证范围。单测覆盖规则和异常分支，接口测试检查命令、事务与依赖方向，集成演练使用临时库和模拟执行者。真实跨宿主投递需独立验收，详见[原生队列](native-queue05.md)。

### 复核翻译项目只读预览

从工程副本运行 `python -B -S -X utf8 -m unittest -v verification.test_project_preview05`。覆盖三线进度、在审与暂停、旧版冻结和后继、交付缺口、缺失与冲突、路径和 SQLite 旁文件。用 `python -B -S -X utf8 -m verification.preview_project05 --example` 查看合成报告。

有相应历史隔离材料时，可按[原样本说明](../packages/project-translation/README.md#离线复核)另行复核。下例使用 A 组，B 组须更换对应的副本和 `--group codex-b`。

```powershell
python -B -S -X utf8 -m verification.preview_project05 --history "$historyCopy" --sample "$sampleCopy" --candidates "$draftCopies" --group codex-a
```

验证器先复制摘要已知的项目证据，在独立安装内沿原协议准备离线收件。预览阶段不建单。两个新进程依次调用模块与旧脚本入口，逐次对比副本文件集合、字节摘要、标识、长度及修改时间，覆盖书稿、队列、审批、游标、工作单、成品及旁文件。两份报告须逐字节相同，随后旧入口仍能核回同一候选。不要把准备样本的操作并入生产预览。

若报告异常，保存原副本和证据，依据[报告读法](control05.md#翻译项目只读预览)核对。不运行恢复、合入或交付命令。撤回预览只需停用该入口或使用上一个完整代码版本，P1 无数据库迁移和新任务定义。

### 复核正式单批

在隔离工程根目录使用标准库。默认启动、旧包清单、已排队定义和运行兼容映射保持原样。演练自建脱敏样式的虚构文本、断点和工作区，不接受外部书稿或会话参数。旧交付文件为断点夹具，本轮产物必须实际编译和回读。

```powershell
python -B -S -X utf8 -m verification.formal_batch05
python -B -S -X utf8 -m unittest -v verification.test_formal_batch05
```

1. 核对初稿漏译的转折和术语、退修意见、前后稿差异、注号归属与第二次审校。检查两次确认的实际输入、请求、附件和收件字节。模拟决定只允许在指定虚构样本、临时安装和受限复核动作中产生。
2. 验证器在 DOCX 回执提交后、PDF 编译时让本次子进程直接退出，预期退出码 73 且无回包。下一进程先查原事件。比较 `interrupted.missing` 与 `delivery.completed_now`，要求书稿、已读回的 DOCX、审批和台账没有重写。专项另在合入事务提交后、文件写出前退出，预期码 74。
3. 以 `counts`、`readback` 对照唯一合入、无后继、正文与成品终点。核实损坏成品、错误回执、越权操作及错误版本均不能继续。只认对应提交与安装中的结果，不据此认定真实原窗、人工判断、对外发布或断电恢复。

回退时停用新根任务入口，保留正式包、两稿、工作单、停止库、调度库和全部副本文件。旧程序只接原有旧任务。新单尚有写入或交付未核清时，须恢复匹配版本，依[原回执恢复](../packages/project-translation/README.md#按原回执恢复)逐项核对，不用旧版重发同一批。

### 复核连续译校

从独立安装开始。以下两项按顺序分别运行，等一项退出再启动另一项。运行时只用标准库。默认不保留临时安装，指定 `--keep` 时在本机临时目录生成新的 `project05-*` 副本并输出其位置。不要借用现有工作区。

```powershell
python -B -S -X utf8 -m verification.volume05 --keep
python -B -S -X utf8 -m unittest -v verification.test_volume_source05 verification.test_volume_template05 verification.test_volume05
```

1. 按[演练材料](../verification/volume05.py)从原页独立拼出五段。比对 `project.json`、`trace.json`、各批 `batch.json` 和 `context.json`。跨页句取 PDF 4–5，注一取 5–6，章末取 6，次章取 7。核查段片顺序、印刷页、段号、注释归属、术语和实际确认字节。选段不可从预制译文推断。
2. 每批核对根目录的预留、就绪、事件、交付登记，章末另查复核决定。批目录保存候选、工作单、调度与停止库、`edition/` 和 `checkpoint.json`。核对一次领取、收存、合入、交付及累计段数 2、3、5。交付人登记后才能考虑后继。[操作参数](../packages/project-translation/README.md#操作端与接续)中 `reconcile` 指向原事件。
3. 第二批在 PDF 文件写入前退出。确认仅本批 DOCX 已回读，恢复前后核对内容、文件标识和修改时间。首批成品和原回执也须保持不变。章界意见缺失、上游凭据变动、已审底稿或调度库与原记录不一致时，相关操作须停止。缺证用例只在另建的合成测试材料上执行。
4. 用独立阅读器打开各批实际 DOCX 和 PDF，逐行比对卷名、作者、章名、章内编号、译文和行内注。核对 `chapters.tsv` 的全卷累计首末位置及章摘要、`compile.json` 的每项文件摘要，再查交接和下一原文锚。卷末须为 `action=end`、`project_complete=false`，没有第四批。

程序回退点为 `9e6342f`。保留完整卷根、整套原安装、绑定与批目录。1.5.0 的在途任务只能在相匹配的静止副本上核对。旧版只接原有旧单，不能用 1.4.0 重发该卷。退回默认版不改变已选批次的许可。

### 复核整卷结案

先准备不带任何业务资料的独立安装。逐条串行运行，等待前一项退出。演练用虚构文字和模拟角色，`--keep` 输出本机临时卷根。不要在留存卷根上做破坏性测试。

```powershell
python -B -S -X utf8 -m unittest -v verification.test_final_docx05 verification.test_final_pdf05 verification.test_final_epub05 verification.test_book05
python -B -S -X utf8 -m verification.book05 --keep
```

1. 从 `project.json` 的原页和 `charter.json` 的分线范围出发，按[连续译校核对步骤](#复核连续译校)逐批核对三组增量成品、登记、批台账及四张工作单。首批退修稿保留原核验与停止决定。第二、三批的 `context.json` 应引用获批修订与术语依据。对照 `final/index.json` 中五段的首末锚、来源、译文、批序和回执。两章各有一处注一。
2. 在 `auxiliary/` 按章和页查回第 1–4 段，对照三份辅助稿及总索引。另查 `collation/report.json` 第 2–5 段的引文、概念、异文和所据译稿。核对各自规则、疑点、停点与回执。比较操作前后批目录中的文件摘要、标识和修改时间。
3. 独立解析 `final/book.docx` 的段落、书签和超链接，检查 PDF 页面、目录、注释矩形与落点并渲染。解开 EPUB 3，按容器、包清单、阅读顺序与导航查 XHTML。逐段核正文，逐章实查注号和书目从正文到目标及返回的两条路径，不能只数链接。DOCX 用文末注释区和内部书签，PDF 用页下注，EPUB 用语义脚注。
4. 核对 `trace.json`、`final/compile.json`、`handover.json`、`approval.json` 与 `close.json`。按 `archive.zip` 内的 `manifest.json` 逐件回查原件，数据库另留。编译中断后只补 EPUB 和两个记录，归档后中断只补结案回执。既有成品和归档不得重写。已结案样本的缺证或错版副本仍须拒绝。

运行包与测试入口只依赖标准库。独立复核可在验证环境另用 python-docx、PyMuPDF 和 ZIP/XML 读取器。程序回退点为 `8b67cdb`。保留完整 1.6.0 安装、契约、冻结绑定与原路径下的卷根，旧程序只处理旧任务。不可降级新任务、借旧包重发或将旧卷追认为已结案。

### 复核换书与同书接续

在新建的离线安装副本中运行以下命令。六项核对共用一次串行演练。去掉 `--keep` 可在退出后回收本次临时安装。验证器只接收预制材料，不接受外部书库、账号或会话参数。

复核当时的纯配置复用用 `0e1d38a` 的完整副本。当前分支的同名测试显式选用 `controlled-submit` 兼容回归。它分别固定本次 `pull05/broker.py` 和 `pull05/runtime_compat.py` 的字节摘要，核对其余文件与旧程序摘要的完整对应，另存实际程序摘要。默认 `reuse05.install` 仍要求原 P5 完整基线。两次结论分开记录。

```powershell
python -B -S -X utf8 -m verification.test_reuse05 --keep -v
```

1. 查临时根的 `installation.json`，对照 `b96e195` 的安装用文件与 1.6.0 包清单。程序摘要只统一 CRLF 与 LF，排除验证脚本和本机登记库。另以原始字节摘要、文件标识和写入时间复核整个安装。首次留存版本缓存后才取基线，各项目只能只读访问共享登记库。
2. 按 `estuary`、`city`、`letter` 三个卷根的原页、授权、批次目录和 `trace.json` 对照。三者首批均是 `bank.P1-2`。核对候选、退修、工作单、调度决定、停止库、批准和交付回执。用 `rejected` 中的请求和拒绝原因逐项核对角色或错版，拒绝必须发生在被测条件。
3. `stopped.json` 和 `stopped/` 留存第一书第二批待审时的事件、预览、文件摘要及静止副本。先核查尚无批准、合入或后继，再按相同事件查恢复后的原卷。保留原路径绑定，禁止从证据副本启动任务。用 `checkpoints.json` 比较四个停点的非活动项目和安装。
4. 对照预制译稿、分线范围与实际归档，按[整卷回读步骤](#复核整卷结案)查三种成品。短文应无注释和书目页，目录仍指向正文。测试样本每章一页，不据此推断长章分页。

本阶段仅增加验证和说明。回退点为 `b96e195`，保留所有原任务、版本与材料。若以后安装用文件或包发生变化，先单列适配并建立新基线，不能仅更新预期摘要来宣称旧版复用。

### 复核指定路线

在独立工程副本中按下列命令串行运行。使用临时目录和无账户配置的隔离环境。演练只接受内置合成样本，不能指定外部项目或宿主。省略 `--keep` 即在结束后释放演练目录。

```powershell
python -B -S -X utf8 -m verification.host_matrix05 --keep
python -B -S -X utf8 -m unittest -v verification.test_host_matrix05 verification.test_host_evidence05 verification.test_host_triggers05 verification.test_host_control05
python -B -S -X utf8 -m unittest -v verification.test_native_proof05 verification.test_translation_versions05 verification.test_translation_skills05
```

已有留存材料时，先从独立交接取得演练根绝对路径和 `trace.json` 的 SHA-256。留在原位置，所有写入方退出后使用只读回查，无需再派发。

```powershell
python -B -S -X utf8 -m verification.host_readback05 --root "$trialRoot" --pin "$traceDigest"
```

1. 分别核对 `project05-codex`、`project05-antigravity`、`project05-forward`、`project05-reverse` 下的 `code/` 独立安装、`1.7.0/` 草稿、项目、契约、`route.json` 与各案 `trace.json`。核对每批工作区的定义和路由、原接收标识及独立日志。真实路径是绑定的一部分，不能改库中路径迁就移动后的副本。
2. 每个 `batch-000N/` 下查 `definitions05.sqlite3`、`scheduler05.sqlite3`、`inbox05.sqlite3`、`native05-<事件>.sqlite3` 与 `stops05.sqlite3`。对照合成会话、原轮次、收件、领取、确认、`simulated-load.json`、候选、审校、批准、唯一写入及 `edition/`。本机逐事件许可在各安装的 `code/extensions/.local05/`。两条换端路线的第二批各有 `interrupted.json`，须核对原事件、尝试与收存稿。不得复制运行令牌、执行日志内的命令或复用许可。

   只读回查将本机收件与外层调度分开。当前样本中，[本机投递](../pull05/dispatch.py)调用一次 `take`，收件库保留独立尝试、`uncertain` 和 `occupied` 指针。[会话占用检查](../pull05/occupancy.py)会再查原工作单的阶段。只有外层原尝试已送达、收件载荷与原目标一致、工作单有对应通知及唯一审批、合入和交付记录、调度已释放占用时，本组才能通过。不要改收件库或据此补发。另一个通知演练的外层 `uncertain` 是未决事件，必须等待证据。
3. 在批次目录外查 `*.accepted.json` 和 `*.boundary.json`。核对下一锚点、首项待办和前批有效稿，区分业务接续与调度后继。按[整卷回读](#复核整卷结案)查两条分线和 `final/`，检查归档根的路线文件、各批建议、结案回执和相应内容摘要。
4. `triggers/trace.json` 与每端的 `preflight.json`、`receiver.json` 及调度库说明四类触发和未决状态。`controls/trace.json`、每端的 `confirmed.json`、`submitted.json`、工作单与停止记录说明撤权、重开和保留稿。总回读工具核对这两份汇总的摘要，细项按各自专项测试对照。真实实测准备另见[证据矩阵](P6宿主验证.md#证据矩阵)。

旧版不迁库。回退时停止选用新根，保留新包、绑定、许可、完整现场与历史证据，旧程序按 `0e1d38a` 和原版契约处理旧任务。不得用 1.6.0 打开 1.7.0 订单、抹去路线或重发在途任务。

### 复核受控候选交接

在全新的离线工程副本、空白临时目录和无账号环境串行执行。只用[内置合成材料](../verification/receive05.py)，与 1.7.0 的四路线原件隔离。默认清理，`--keep` 留存新演练。只读复核已有结果时仅用最后一条命令，传原位置的绝对路径与另外取得的总记录摘要。

```powershell
python -B -S -X utf8 -m unittest -v verification.test_receive05 verification.test_catalog05.CatalogTests.test_builtin_edition_fallback_stays_pinned
python -B -S -X utf8 -m verification.receive05 --keep
python -B -S -X utf8 -m verification.receive_readback05 --root "$trialRoot" --pin "$traceDigest"
```

- `project05-forward/` 和 `project05-reverse/` 各保留独立 `code/`、`1.8.0/` 草稿、`trace.json` 和 `submissions.json`。对照 `entries` 中的事件，在各 `batch-000N/` 查 `native05-<事件>.sqlite3` 的 `binding`、`delivery`，核对 `submission_reserved`、`stored`、核验、决定与唯一合入。另查 `scheduler05.sqlite3`、`inbox05.sqlite3` 及 `stops05.sqlite3`。事件级正文与 Skill 许可位于安装的 `extensions/.local05/`，不能转用或外发。
- 首批两单分别核对退回的 `candidate-1.json` 和获批的 `candidate-2.json`。原模拟日志在退修后继续追加，按各单留存的前缀长度及摘要核对，并核回末单原轮次。第二批在纠正后换用新许可，`checkpoints` 分别对应预约已提交而文件未写、文件已写而收存事务未提交。对照原事件、摘要、文件标识和写入时间。无权或不明时只核查，不替执行端补交。
- `controls/trace.json` 对应独立合成负例。核对暂停撤权、错轮和硬链接目标拒绝后无收存。损坏反例只在本次隔离演练中临时移除已结束的退修单预约，再恢复原字节。禁止在留存原件上重复注入。
- [只读工具](../verification/receive_readback05.py)核对原单、许可、候选、模拟加载与交付，逐项比较 `final/archive.zip` 和卷根文件。它不读取真实会话，也不签发许可。模拟身份、模拟加载和模拟决定不能证明真实端能力。真实测试仍须按[专项清单](P6宿主验证.md#专项授权与停止条件)另行确认。

回退时停选 1.8.0，保留原工作单、许可、扩展和日志。旧任务仅用 `be082d3` 与对应快照在独立副本恢复。禁止降级接管新单、把正文入口移植到旧包或令旧后继继承新权限。

## 验收记录

每条记录写明原验收编号、纲领条款、阶段、提交、包与流程版本、样本、环境、预期、实际结果、差异、证据位置、未测项和回退条件。按[产品验收标准](开发纲领.md#第八章-产品验收标准)分别记录以下对照。

| 验证目的 | 核对什么 |
| --- | --- |
| 重开原项目 | 与不中断路径比较原文边界、有效修订、批准、合入次数、交付缺口及下一步。外部写入与数据库回执分开。 |
| 换书复用 | 比较程序与配置差异、逐段覆盖、术语、成果位置及回读。两份同源副本只能证明可重复。 |
| 指定换端 | 对应交出和接收事件、会话、尝试、代次、目标首项待办和旧权失效。加载凭据须来自本端本轮。 |

合成协议、历史回放、真实会话、实际模型译校、人工决定和成品回读分开记录。程序通过数、候选摘要或字面相同不能证明语义质量。引用[历史验收矩阵](原生会话0.5.md#a01a09-验收矩阵)及[历史成品复演](chapter05.md)时保留当时的环境、失败记录和限制，新结果写入当期记录。

## 迭代与兼容

1. 先确认分支、提交、未提交改动及当前任务。续接沿用已指定分支。独立新工作可从已同步的 `main` 建短分支。保存基线、预期结果和失败条件。
2. 一次只处理一项。工程变更在原功能目录同步维护代码、测试和说明。保留工作区、默认离线入口、六个启动配置、旧命令与 CLI、JSON、MCP、宿主注册路径、历史数据库、依赖和冻结的执行清单。
3. 程序改动先做专项对照，再检查格式和全量离线回归。核对首次打开、默认启动和涉及的宿主流程。命令验证、桌面实操和未测部分分列。无法解释的差异保留现场，禁止删除测试、降低断言或改期望摘要来消除失败。
4. 回读实际输出，记录差异和未测项，更新交接。检查无私有数据和无关改动后按授权独立提交、评审。合并、远端推送及下一阶段按用户要求处理。
5. [兼容入口](structure05.md#当前依赖)中的旧脚本和带编号包仍服务历史实例。移除前须核对工作区、绑定、历史任务、打包清单与测试。新脚本可使用 `python -m automation`。

## 回退与对账

发生版本、材料、审批、回执或外部成果不一致时，停止受影响副本的新派发，保留错误、待办、候选及一致快照。区分两种回退。

- **回退默认版本**按[登记与保护规则](rules05.md)切换，保留已引用版本。已入队、在途、暂停、重开和后继沿用原绑定。缺包先核对原件，不换键重发。
- **回退程序**在新目录配对调整前的完整提交和对应的调整前快照，包含定义、扩展、登记库及环境绑定。不要混用单个旧模块和新版兼容表，不用旧程序直接接管升级后的活动库。

先离线比对最后回执、在途领取、原轮次、游标、台账和外部文件。已发生的新写入须先对账，不能用旧快照覆盖。结果不明时等待，核实差异且获准后才恢复原单。

## 外部接口参考

任务、计划和 Skill 的组织参考 [Codex 自动化](https://developers.openai.com/codex/app/automations/) 与 [Skills](https://developers.openai.com/codex/skills/)。宿主启停、会话与权限预检参考 [Antigravity 自动化](https://antigravity.google/docs/commands/automation/) 与 [Skills](https://antigravity.google/docs/skills/)。可复用定义和固定版本引用参考 [GitHub Actions](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows)。宿主文档仅供设计参考，项目可用性须由本地证据确认。
