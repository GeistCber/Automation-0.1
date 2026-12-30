# 开发与验证

动手前完整阅读[开发纲领](开发纲领.md)，再核对[续接记录](续接.md)和实际工作树。按 A01–A09 记录本次影响范围、对照结果与尚未验证的行为。

从仓库根目录运行 `python -B -X utf8 -m automation`。默认使用临时数据库，可以离线验证事件去重、延期和重启恢复。运行 `python -B -X utf8 -m automation exercise` 可检查盘点链路。真实宿主需要单独绑定，操作说明见[运行手册](运行手册0.5.md)。

## 按改动找代码

| 要改的行为 | 从哪里开始 | 如何验证 |
| --- | --- | --- |
| 命令行参数、退出码、JSON 输出 | [参数校验](../automation/arguments.py) → [路由](../automation/cli.py) → [命令实现](../automation/commands.py) | `test_cli_contract` |
| 盘点、差额和本地执行者 | [盘点适配器](../jobs/inventory/adapter.py)和[隔离进程](../jobs/inventory/worker.py) | `test_business05` |
| 版次、译校和副本合入 | [译校目录](../jobs/edition)内的材料解析、快照校验、对照及合入。旧核校任务使用[双语核校规则](../jobs/translation.py) | `test_edition05`、`test_edition_isolation`、`test_edition_restart05` |
| 增加可选业务和流程 | [业务注册表](../jobs/registry.py)、[定义样例](../extensions/business05)、[定义校验](../pull05/plan.py) | `test_plan05` |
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

新业务优先放在 `jobs/<业务名>/`，按需要拆分解析、校验和存储。通过注册表选择业务。生产模块可以调用共用库，不能依赖 `verification` 或命令行入口。测试通过公开命令和业务接口检查结果。每个业务无需预建一套空目录。

## 修改边界

- **配置和数据**　译校的历史配置及快照放在 [config/translation](../config/translation)，由 [config](../config/__init__.py) 按源码位置定位。流程定义和样例放在 [extensions/business05](../extensions/business05)。实例数据库、会话记录和本机绑定应留在专用副本。
- **消息和协议**　原生通知的文字用于关联取证。改文案时先考虑已有任务如何继续核验。保留协议规定的 JSON 字段、动作名和已登记的脚本路径。涉及事务边界的 SQL 随对应存储操作维护，查询值使用参数绑定。
- **可读性**　Python 函数和局部变量用 `snake_case`，类用 `PascalCase`，常量用 `UPPER_SNAKE_CASE`。给公开接口和复杂流程补充类型及文档字符串，说明输入、返回值、副作用、事务边界和重试条件。
- **格式**　[pyproject.toml](../pyproject.toml) 设置 100 列和 Ruff 的 E501、类名、函数名及参数命名检查。动作包清单用摘要锁定 `run.py`。格式工具跳过这类脚本，修改它们时须同步核对动作清单、历史批准和兼容性。

## 运行验证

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

## 迭代与兼容

1. 从同步后的 `main` 新建短分支，例如 `git switch -c feat/inventory-export`。一个分支完成一项可独立审查的变更。
2. 在原功能目录修改代码、测试和说明。用 Git 提交记录演进，避免复制目录或给同一功能重复追加版本后缀。
3. 先跑对应测试，再跑格式检查与全量离线测试。核对差异中没有私有数据，再评审、合并回主分支。
4. 现有 `automation03.py`、`automation04.py` 和 `automation05.py` 分别服务迁移演示、统一动作和原生领取。移除入口前先迁移工作区、宿主绑定、历史任务和测试。新脚本可直接使用 `python -m automation`。
