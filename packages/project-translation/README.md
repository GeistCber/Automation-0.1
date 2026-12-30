# 单批译校扩展 project-translation

本包在 Automation 0.5 的独立安装中处理一个明确授权的批次，终点是**收存候选，等待核验**。不附书稿、私有提示词、会话绑定或 Skill。默认启动不安装本包，旧业务 `edition` 和历史任务继续用原绑定。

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
