# Automation 0.5 的本地扩展和版本控制

同一份计划可用于两个宿主。计划决定任务范围、材料限额、宿主和流程。扩展提供业务实现、提示词和依赖。调度器在根事件入队时保存两者的绑定。后继在前一批批准后接入实际末段和回执，继续使用相同的版本。

## 先选生效范围

| 想改什么 | 入口 | 生效范围 |
| --- | --- | --- |
| 当前工作单的要求 | `correct`，再由原执行者 `confirm` | 撤销旧提交许可，保留原业务版本与授权。见[纠正与复核](revision05.md)。 |
| 以后新开的任务 | `rules draft`、`diff`、`install`、`select` | 只影响新根事件。已排队的根事件及其尚未生成的后继都保留原版本。 |
| 指定的待投递事件 | `rules migrate` | 限未暂停、从未尝试、尚未建单的根事件。只允许兼容的已启用目标。 |
| 停用或切回 | `rules disable`、`rollback` | 停用阻止新选择，回退重新指定默认版本。不会暂停、重派旧单或改写已批准的段落。 |

统一入口为 `python -m automation`，兼容旧的 `python automation05.py`。以下命令均应在独立实验安装中执行。默认启动和 `exercise` 继续离线，不读取本地扩展。交互式 CLI 逐次读取登记。长期运行的 MCP 或工作进程在启动时取得登记视图，更新后应在没有在途操作时重开相应测试进程。直接使用 Python 接口时，在 `with automation.plugins.registered():` 中完成同一组操作。

## 查看和修改

以下例子以现有译校规则为起点。先用编辑器在安装区外准备 UTF-8 纯文本 `$prompt`。译校 1.0.0 的规则为一行，不应附加文件签名或末尾换行。省略 `--prompt-file` 会保留原提示词。草稿目标 `$draft` 必须是已有父目录中的新目录。

```powershell
python -m automation rules list
python -m automation rules show --business edition --version 1.0.0
python -m automation rules draft --business edition --from-version 1.0.0 --version 1.0.1 --prompt-file $prompt --dest $draft
python -m automation rules diff --business edition --from-version 1.0.0 --source $draft
python -m automation rules inspect --source $draft
```

`diff` 列出两份清单的文本差异，包括原始提示词、流程文件和实现摘要。也可以用 `--version` 取代 `--source` 对比已安装版本。修改 Python 实现或依赖时还须审查对应文件的实际差异，更新新包内的文件清单，再跑回归。不要更改原版本或用新摘要掩盖旧版漂移。

首次从内置版导出时，草稿携带流程、材料组装、渲染、校验、复核、对照和合入模块。保留兼容的共用工具协议、配置入口、动作接口与历史数据读取接口。原工作流没有独立 Skill 输入，`skills` 保持为空。独立文件依赖按包内路径和原始字节核验，代码按 LF 核验。不会自动搜索全局同名 Skill，也不自动向宿主追加提示词。

独立业务 `project-translation` 另有[可选 Skill 调度](../packages/project-translation/README.md#可选-skill-调度)。通过专用草稿选择阶段依赖，`rules skill-permit` 只预览已排队事件的授权模板。普通 `rules draft` 仍按原规则复制依赖。已有 `edition` 资产不会因此获得执行权限。

## 安装、选择和恢复

Python 扩展在本机进程内执行，拥有该进程的文件权限。这里只接受操作者审查过的代码。摘要校验可识别内容差异，不能证明作者身份或限制代码权限。使用独立核对后认可的清单摘要 `$approved`，不要将未知包的输出直接传给安装命令。

```powershell
python -m automation rules install --source $draft --expected $approved
python -m automation rules select --business edition --version 1.0.1 --expected $approved
python -m automation rules history --business edition
python -m automation rules bound --home $work --event $event
python -m automation rules rollback --business edition --version 1.0.0 --expected $original
```

安装只登记，选择后才可用于新根事件。历史内置 1.0.0 的清单摘要为 `dca856a9ad15cb8413dc092f13eea2dccf01a52aa5917a2c846dd07c8237a8ab`。已建单用 `bound` 只读核对绑定、当前安装路径、代码摘要、底稿请求摘要、候选与回执。它不会运行包内代码。单次纠正后的实际下发以该修订的确认记录为准。尚未建单用 `scheduler show --home $work --event $event` 查看 `payload.package05`。

确需迁移尚未投递的单子，先复核当前工作单的原摘要 `$original`，再指定目标、目标摘要和依据。程序重新检查计划、绑定、授权、限额和已冻结的流程。变更与调度审计在同一事务中提交。禁止对后继单和曾经尝试派发的事件做此操作。

```powershell
python -m automation rules migrate --home $work --event $event --business edition --from-digest $original --version 1.0.1 --expected $approved --text "已复核待投递样本的规则变更"
python -m automation rules disable --business edition
python -m automation rules remove --business edition --version 1.0.1 --expected $approved
```

上面三条是独立操作。最后一条仅允许移除非默认且从未被引用的外部版本。已引用版本保留供续接和审计，迁移事务失败时也可能保守保留。没有跨机器引用回收机制。内置兼容版不可卸载。不要删除 `extensions/.local05` 的登记库。备份须同时保留任务库、定义、扩展版本和匹配的运行环境，重新部署时核实新机器的信任范围。

安装或撤销进程中断时，核对原始独立来源和摘要，显式重试原命令。未知目录、链接、无标记的既有目录或异物都不应覆盖。

### 本地原版本恢复

安装外部包或为工作单保留该版本时，登记库一并保存清单、实现、流程和声明的依赖文件。重新打开工作单时，只有版本仍登记、已有引用记录、整个版本目录缺失、缓存完整且摘要与绑定一致，才允许恢复。用 `python -m automation rules history --business $name` 核对。仅有 `restore_checked` 表示已核验缓存，须进一步确认目录是否已发布。`restored` 表示发布后已重新核验。停用不会给新任务开放旧版本，恢复也不切换默认版本。仅查看登记和排队记录不会重新安装目录。

旧安装若从未留存缓存、目录只缺少部分文件、依赖变化或存在链接，保留现场，按[失配处理](revision05.md#扩展与在途任务)恢复原包并显式解除等待。不要把另一版本改名顶替。内置兼容版和外部包未声明的公共运行依赖须另外保留。缓存位于同一个本地登记库，不能替代整机备份，也不能证明宿主实际读取了某份 Skill。

## 接入另一项业务

[独立盘点样例](../verification/release_samples/stock-check/1.0.0)和[示例计划](../verification/release_samples/stock-check-plan.json)展示最小包。清单标明业务、包名、版本、接口、流程、提示词及文件摘要。入口提供 `job()`，返回当前 `Job` 接口。多文件实现也可提供 `bundled_job(local)`，从本版本清单加载指定模块。每次绑定得到独立适配器，接收者不指定 Python 路径。兼容升级沿用相同的授权范围契约、工具结构和交付能力。通用接口与旧版应用仍保留内置业务依赖，本次未删除历史入口。

## 离线证据

| 试验 | 观察结果 |
| --- | --- |
| [两张单交错运行](../verification/test_plugins05.py) | 旧单在 1.0.0 排队，2.0.0 生效后才建单。1.0.0 使用 `jobs/edition/adapter.py`，2.0.0 使用 `extensions/book-translation/2.0.0/plugin.py`。同一测试校记“本段待修订”在前者通过结构校验，在后者被拒。恢复、重放和后继仍按原版本处理。 |
| [规则草稿和回退](../verification/test_plugins05.py) | 原样导出的 1.0.1 使用独立的渲染、复核和合入文件。另在两份临时包分别追加空格或改变一个标点，实际确认响应保留指定差异。缺失合入模块时拒收候选并等待，恢复原文件和显式恢复后可继续。 |
| [版本目录](../verification/test_catalog05.py)、[原生停止接口](../verification/test_release_boundaries05.py) | 覆盖安装与撤销进程退出、引用与移除竞争、未登记文件和依赖变更。合成两端事件验证缺包或停用时的停止、旧代次拒绝及去重。没有进行断电或真实原窗停止实验。 |
| [受控迁移](../verification/test_migration05.py)、[原位置](inplace05.md) | 默认回退后目标单仍执行迁移版本，审批和回执约束保留。测试镜像保留历史字节，仅追加两批获批样例，止于 §87。正式写入禁止。 |
| [独立盘点](../verification/test_stock_plugin05.py) | 新业务独立安装，两个货号差额为 −2 与 +3。逆序被拒，重复提交和合入均只产生一次效果。停用后旧事件仍可查询，不能用新键重派。 |
| [缺包恢复](../verification/test_release_cache05.py) | 1.0.1 和 2.0.0 的校验实现及测试依赖不同。在排队、领取前后分别移走整个版本目录，停用后旧单仍按绑定恢复，逐文件核对原字节。测试依赖未注入译校提示词。 |

业务判断仍以原译校项目为准。04、05、06 三份工程归档的对照分别覆盖旧版全程、排队后升级、两批间升级和新版全程。每组 33 条记录一致。首批工作提示词为 2,132 字节，SHA-256 前缀为 `83baa2618c2c`。次批和恢复后均为 3,269 字节，前缀为 `6b43229ef760`。工具核对完整摘要。只在同一组固定输入下比较这些数字。详见[抽样和未测边界](revision05.md#独立对照)。

07 号归档在 Python 3.12.10 和 3.14.3 各通过 342 项测试。当时按工作区六项启动配置在新副本逐个执行相应命令，均正常退出。04 是工程基线，无法代替更早期缺失的未提交工作树。

07 之后的[建单和中断恢复](budget05.md)保留原 28 项清单，严格按整组兼容映射核验新版运行依赖。正常两批对照继续核验完整字节。另见[历史完整末批回放](chapter05.md)。个人 Codex 和反重力的实译对照、实际模型上下文和跨机迁移仍需单独验证。
