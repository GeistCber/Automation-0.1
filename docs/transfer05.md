# Automation 0.5 单工作单迁移

用统一入口 `automation05.py transfer`，可把一张暂停单、已收存候选、待人工复核或已人工决定但未合入的工作单迁入独立材料副本。接收端重新核对材料、定义和动作包，创建本地运行实例并重新绑定宿主。导入本身不唤醒宿主、不提交候选、不自动恢复。

## 移动什么

| 信息 | 迁移处理 |
|---|---|
| 业务范围、工作单、尝试标识、交接记忆 | 保留事件号及用于还原候选的业务尝试编号。按摘要核对目标材料和交接记忆。业务尝试编号不能领取或提交。 |
| 版本、额度与规则 | 保存源日志摘要、源修订号、已使用的领取次数、原定义与动作约束摘要。目标须有相同定义和材料。运行实例及阶段令牌重新生成，领取代次递增。 |
| 暂停和已核对引文 | 重建同范围的暂停锁、停止原因及来源摘要，保留核对行、引文摘要与原领取代次。移植进度记作 `progress_imported`，不会生成一次新原窗操作。停止实验的只读限制继续生效。 |
| 候选 | 库存只带差异数。翻译只带原文与译文的定位、结论和意见。目标从已备材料还原，重新校验引文及候选摘要。 |
| 验收和批准 | 已验收候选进入原人工复核或终态。来源标为 `verified-transfer`，保留原验收摘要。已批准决定必须匹配该候选。待审批时必须从目标重新读取复核令牌。 |
| 机器绑定 | 不复制旧数据库、原始日志、宿主会话、观察器、许可、原生轮次、账号配置、调度表和路由。目标重建本机领取限制及已批准范围。 |

未纠正的快照继续使用 `business-checkpoint-05/1`。新纠正单使用 `/2`，保留修订号、材料与指令摘要、尝试编号和已识别旧稿摘要。目标重新签发许可。旧数据库若保留了 `correct` 记录，可从源端重新导出未提交的纠正单。仅有旧 `/1` 文件时无法反推其指令是否源自纠正。已收存候选保留原身份。此入口限原有双语核校和盘点单，不迁移整条原生译校队列。

快照会包含业务指令和核校意见，请在发出前审阅。发现路径、凭据样式、长标识串或不支持字符时会拒绝导出。程序无法判断普通姓名、短语是否为个人信息。请只处理已确认可迁移的业务内容。不要把旧 SQLite 库或本机配置作为迁移包附带外发。

## 操作示例

PowerShell 示例使用库存盘点。请在项目根执行。令 `$src` 为源副本，`$event` 为工作单编号，`$snap` 为尚不存在的快照文件，`$dst` 为全新的目标材料目录。运行期间停止源和目标副本的调度，保留源副本以便对账。不要同时在两台机器上继续同一个业务实例。

1. 在来源核对状态。对尚需继续的模型工作，先由操作人明确暂停，再导出。已有候选时先在原机验收为宜。若处于领取中、验收中、未对账、已合入、依赖其他工作单或同范围有其他停止记录，请先留在来源处理。

```powershell
python -B -X utf8 automation05.py audit --home $src --event $event
python -B -X utf8 automation05.py transfer export --home $src --event $event --file $snap
```

2. 把输出的 `digest` 单独记在可信渠道，接收端从该渠道取作 `$digest`。摘要检测错包或改动，不提供来源签名。只接受可信操作人核验过的快照。

3. 目标副本须有原有业务材料。库存用相同版本的 `inventory.json`。翻译要求本地已有独立书库副本、`checkpoint-02.sqlite3` 和原来参与核对的 `prior-04.sqlite3`，只在已授权且材料齐备的环境中使用。迁移程序不会从源端导出这些材料。不要在已有工作单的目录还原。目标文件系统需支持硬链接。

4. 在目标端安装相同版本定义，指定目标宿主、已确认的新会话 `$thread` 和工作区。下面选择 `antigravity` 作为目标。旧版无定义工作单省略安装及 `--definition`，不要给旧单新增授权。

```powershell
$definition = 'extensions/business05/count-plan.json'
python -B -X utf8 automation05.py plan install --home $dst --definition $definition
python -B -X utf8 automation05.py plan bind --home $dst --host antigravity --thread $thread --workspace $dst
python -B -X utf8 automation05.py transfer restore --home $dst --file $snap --digest $digest --host antigravity --thread $thread --definition $definition
python -B -X utf8 automation05.py audit --home $dst --event $event
```

5. 按目标状态处理。只有需要继续且已授权的暂停单才执行下面两步。`$remaining` 填本轮实际可用百分比。没有可信数值时不要假定额度充足。下例只登记本机待领消息。

```powershell
python -B -X utf8 automation05.py resume --home $dst --event $event
python -B -X utf8 automation05.py wake --home $dst --event $event --local-outbox --remaining $remaining
```

- `paused` 保持阻塞。原因为 `reconcile_cancel` 时需要先核查来源，再通过 `resume --text` 指明恢复依据。
- `submitted` 的原生证据尚未核验。目标保留候选，拒绝换对话补造证据或重派。回原机对账，完成验收后再导出至另一个新副本。
- `review` 可通过目标端 `report` 得到新复核令牌。请在目标本地查看，不要复制到共享记录。
- `closed` 保留批准或拒绝决定。合入是单独的本地操作。源机若已合入则拒绝导出。离线迁移不提供跨机器并发排他或分布式合入保证。

若还原过程中断，先检查目标副本，尤其是可能已安装的范围锁。不要绕过锁直接派单。请保留故障目录，在另一个全新副本核对后再还原。

## 离线复验

`python -B -X utf8 -m unittest verification.test_transfer05 -v` 在临时目录测试两种业务。库存使用内置样例与实际适配器，翻译使用合成材料和真实引文校验。没有接入真实桌面、模型或原书库，不能凭此宣称已在另一台物理电脑或另一个真实账号完成验证。
