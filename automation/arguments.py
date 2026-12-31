"""Command-line syntax and validation of mutually exclusive delivery modes."""

import argparse
import os
from pathlib import Path

from kernel03.graph import require
from pull05.session import session


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Validate options before opening a database or contacting a host."""
    parser = argparse.ArgumentParser(
        description="Automation 0.5 · 默认在临时目录演示离线事件处理。",
        epilog=(
            "子命令分组：preview、formal、volume、book、bridge、worker、relay、"
            "plan、scheduler、transfer、exercise"
        ),
    )
    parser.add_argument(
        "op",
        nargs="?",
        default="demo",
        choices=(
            "demo agent mcp prime emit hook-spec wake watch wait list status report "
            "pause resume correct verify decide resolve-issue audit retry-budget"
        ).split(),
    )
    parser.add_argument("--home", type=Path)
    parser.add_argument("--host", choices=["codex", "antigravity"])
    parser.add_argument("--thread")
    parser.add_argument("--event")
    parser.add_argument("--key")
    parser.add_argument("--plan", help="副本中已显式安装的定义名")
    parser.add_argument("--from-plan", help="超限事件的原计划摘要")
    parser.add_argument("--to-plan", help="明确核准的新预算计划摘要")
    parser.add_argument("--remaining", type=float, help="本次操作前实测的剩余额度百分比")
    parser.add_argument(
        "--local-outbox", action="store_true", help="定义式工作单只入本机待领队列，不启动任何客户端"
    )
    parser.add_argument("--text", default="")
    parser.add_argument("--turn")
    parser.add_argument("--then-host", choices=["codex", "antigravity"])
    parser.add_argument("--then-thread")
    parser.add_argument("--choice", choices=["approve", "reject"])
    parser.add_argument("--token")
    parser.add_argument("--issue", help="人工复核报告中的完整疑点标识，仅用于 resolve-issue")
    parser.add_argument(
        "--trigger", choices=["external", "manual", "result", "timer"], default="external"
    )
    parser.add_argument("--due", type=float)
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--watch-seconds", type=int, default=0)
    parser.add_argument("--stop-channel", choices=("hook", "dual"))
    parser.add_argument("--review-only", action="store_true", help="真实核校实验，禁止提交候选")
    parser.add_argument(
        "--probe-seconds",
        type=int,
        default=0,
        help="仅供测试原窗按钮，领取后保持命令在途，不执行核校",
    )
    parser.add_argument("--codex-home", type=Path)
    parser.add_argument(
        "--desktop-outbox", action="store_true", help="只返回原生定向消息，由当前个人区主对话投递"
    )
    args = parser.parse_args(argv)
    if args.op == "retry-budget":
        require(
            args.event and args.from_plan and args.to_plan and args.text.strip() and not args.send,
            "需要超限事件、原计划与新计划摘要及明确依据，不能同时发送",
        )
    else:
        require(args.from_plan is None and args.to_plan is None, "仅预算恢复可指定计划摘要")
    if args.op == "resolve-issue":
        require(args.issue and args.text.strip() and args.token, "需要疑点标识、处理依据和复核令牌")
    else:
        require(args.issue is None, "仅 resolve-issue 接受疑点标识")
    require(not args.plan or args.op == "emit", "仅可在 emit 创建时选择定义，旧单使用冻结的定义")
    if args.local_outbox:
        require(
            args.op in ("emit", "wait", "wake")
            and not (
                args.desktop_outbox
                or args.watch_seconds
                or args.probe_seconds
                or args.stop_channel
                or args.review_only
            ),
            "本机待领队列不能混用专用停止测试入口",
        )
    if args.desktop_outbox:
        require(
            args.op == "wake"
            and args.stop_channel == "hook"
            and args.review_only
            and args.thread
            and session("codex")
            and args.codex_home
            and os.environ.get("CODEX_HOME")
            and args.codex_home.resolve(strict=True)
            == Path(os.environ["CODEX_HOME"]).resolve(strict=True),
            "需指定本区、当前主对话与专用目标，且仅允许单钩子核校",
        )
    return args
