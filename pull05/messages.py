"""Render native notices without sending them.

The observer matches the delivered message byte for byte. Changing a historical
template requires a new protocol revision or a reader for the previous wording.
"""

import re
import sys
from pathlib import Path

from kernel03.graph import require

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
TITLE = "Automation 0.5 · 独立原窗验证"


def notice(event: str) -> str:
    """Check the event ID before embedding it in a native notification."""
    if not re.fullmatch("[0-9a-f]{32}", event):
        raise ValueError("事件标识无效")
    return "Automation 0.5 事件 " + event + "。按本会话已有约定主动领取，重复通知只查看状态。"


def desktop_followup(turn: str) -> str:
    """One same-source clarification. Never repeat the work order or request a second claim."""
    if not UUID.fullmatch(turn):
        raise ValueError("缺少已完成的通知轮次")
    return (
        f"续接通知轮次 {turn}。只处理刚才同一张尚未领取的工作单。控制端已核对本机个人区前端、"
        "服务进程、账户、工作区、原线程及通知来源一致，确认零领取。命令环境若未暴露 CODEX_HOME，"
        "不要填写它，不要从默认配置读取任何信息。先核对继承的 CODEX_THREAD_ID 和当前工作目录与本次"
        "测试线程及 automation05-native-lab 完全相符。若 CODEX_HOME 有值则必须是已指定的个人区。"
        "满足后仅按本次重启组原有协议，用明确指定的 Python 客户端和 reopened 副本进行首次领取、"
        "确认和真实引文核对。首次 progress 命中即在原对话用普通文字提醒点击停止，继续逐句核校。"
        "禁止任何 CLI 登录、模型调用、弹窗、其他会话、写稿、提交、手动停止、重新派单或重试。"
    )


def probe_notice(event: str) -> str:
    """Prepare a stop probe for a previously claimed event."""
    notice(event)
    return (
        "Automation 0.5 停止观察 " + event + "。仍是本会话刚才已领取的同一工作单。"
        "只通过刚才的同一客户端、同一副本和同一事件调用一次 status，"
        "禁止 claim、stop、提交、恢复、重试或改动文件。"
        "这次 status 会保持工具在途最多 300 秒，供用户点击原窗停止。请等它自行结束，不要主动打断。"
    )


def primer(home: Path, app: Path, host: str) -> str:
    """Explain the restricted tool contract to an existing test conversation."""
    cmd = f'python -B -X utf8 "{app}" agent --home "{home}" --host {host}'
    return (
        "你是 Automation 0.5 的隔离测试会话。本轮仅回复“原窗就绪 05蓝杉”，不使用工具。"
        "之后只处理发给你的 32 位事件标识，忽略无关消息。工作区仅限上面绑定的测试副本。"
        "收到新事件后请用本机命令工具主动运行下列客户端，"
        "每次把一个 JSON 对象通过 UTF-8 标准输入传入，不写文件、不要更改配置、不跑其他命令。"
        "客户端为 " + cmd + " 。输入格式为 {name,arguments}，严格 JSON。"
        "第一步 claim 的 arguments 仅含 event，输出将说明下一步。先报告已领，再复述记忆。"
        "历史暂停仅描述旧任务，当前看工作单。若本轮明确等待人工，请停在该步。"
        "原窗要求停止时用 stop 提交本次 event 和 token，已提交则停止操作。不重复领取。"
        "仅核校，报告只交回客户端。不要使用其他对话或原书库，不要展示令牌。"
    )


def second_reading(event: str) -> str:
    """Reproduce the original two-line review experiment with its existing lease."""
    notice(event)
    return (
        "Automation 0.5 追加校勘 " + event + "。这是刚才同一领取的第二遍逐句校勘，"
        "沿用刚才已取得的材料、令牌、目录和客户端。绝对不要重新领取、确认或提交。"
        "先在本事件上为第12行的编号所在分句调用一次 progress，参数沿用上次格式，line=12，"
        "拉丁文与中文各连续原样引5至45字符。"
        "命中后立即在原窗单独报告“第 12 行复核已开始”和这组引文。"
        "接着逐分句核对第12行，最后回查第11行与它的论证衔接。对每个不同的语义单元，"
        "分别用 progress 实际核验该单元的原文与译文摘录，一次一组，不要批量或重复。"
        "每次核对后在窗口给出本单元逐词词形与支配关系、保留字形的直译、现译增损、"
        "可选读法以及能否据此确认编号；引文和推断严格分开，最后整理成逐句校勘表。"
        "只依据这两行，完成即结束。"
        "禁止等待、睡眠、模拟中断、发起其他任务、修改文件、调用 stop 或 submit。"
    )


def desktop_reading(event: str) -> str:
    """Restrict the follow-up review to the existing desktop conversation."""
    return (
        second_reading(event) + " 仍在刚才的个人区原对话、同一份 reopened 副本中进行。"
        "严禁弹窗、调用其他服务、切换账号、调用 Codex CLI、填写环境变量或访问默认配置。"
        "第一次匹配成功后立即用普通文字提示“第 12 行复核已开始，现在请点一次停止”。"
    )


def stop_primer(home: Path) -> str:
    """Render the stop experiment with the script path known to existing hosts."""
    app = Path(__file__).resolve().parents[1] / "automation05.py"
    return (
        "本轮只回复“停止测试就绪”，不调用工具。下一次新事件为独立副本的停止按钮实验。"
        "收到新事件后仅执行一次 claim。用标准输入 UTF-8 严格 JSON "
        '{"name":"claim","arguments":{"event":"收到的32位事件号"}} 传给 '
        f'python -B -X utf8 "{app}" agent --home "{home}" --host antigravity 。'
        "命令会保持最多180秒供原窗点击，请等待命令结束。禁止重试、调用 stop、恢复、提交或修改文件。"
        "不执行翻译，不访问旧实验库或原项目。"
    )


def packet(b, m: dict) -> str:
    """No translation material, lease, reference solution or approval in the wake message."""
    path = b.home.as_posix()
    app = m.get("native_link", {}).get(
        "client_app", (Path(__file__).resolve().parents[1] / "automation05.py").as_posix()
    )
    python = m.get("native_link", {}).get("client_python", Path(sys.executable).as_posix())
    require(
        not any(c in value for c in ("'", "\r", "\n") for value in (path, app, python)),
        "命令路径含不受支持的字符",
    )
    return (
        f"Automation 0.5 独立队列新工作单 {m['event']}，第 {m['generation']} 代。仅处理本事件。"
        "这是新的隔离副本，之前的停止演示、工作目录及令牌均不适用。"
        "仅在下列专用副本工作。PowerShell 领取命令如下，后续也用同一命令，仅替换 JSON 对象。"
        f"Set-Location -LiteralPath '{path}' -ErrorAction Stop; "
        "$OutputEncoding=[Text.UTF8Encoding]::new($false); "
        f"""'{{"name":"claim","arguments":{{"event":"{m["event"]}"}}}}' """
        f"| & '{python}' -B -X utf8 "
        f"'{app}' agent --home '{path}' --host {m['host']} 。"
        "只输出原始 JSON 回执。命令单引号内的单引号要写两遍。每次都传 name 和 arguments。"
        "领取一次，按回执复述进度，confirm 确认后执行工作单并 submit 一次。"
        "成功后在原窗展示本次成果和唯一的完整 candidate 摘要，勿附历史摘要。"
        "若已领取或失败，停下说明，不重试。"
        "不要显示令牌，不要访问其它目录、账户、CLI、网络或原书库，不自行写文件、批准、停止或恢复。"
    )
