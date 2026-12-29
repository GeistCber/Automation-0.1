"""设计样本的离线预演。只读 JSON 与可选的项目文件，不接入宿主或执行书稿脚本。"""

import argparse
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import TRANSLATION_DIR
from jobs.edition.snapshot import canonical_digest as canonical_digest
from jobs.edition.snapshot import check, read
from jobs.edition.snapshot import resolve as resolve
from jobs.edition.snapshot import verify as verify_snapshot

BASE = Path(__file__).resolve().parent.parent


def propose(rules, *flags):
    """只演算第一个匹配的建议，任何结果都不是执行许可。"""
    rows = rules["dispatch_checks"]
    check(set(flags) <= {name for name, _ in rows}, "存在未声明的条件")
    return next((action for name, action in rows if name in flags), rules["no_match"])


def simulate_transitions(rules):
    # 只检验阶段与角色的顺序，模拟的确认事件假定已有回执。不会产生真实回执。
    spec = read(TRANSLATION_DIR / rules["transitions"])
    routes = {(a, e): b for a, e, b, _ in spec["normal"]}
    branches = spec["branch_per_effect"]
    branch_events = set().union(*branches.values())
    lost, restore = spec["lost_outcome"], spec["reconcile"]
    for case in spec["example_traces"]:
        phase = spec["initial"]
        for item in case["events"]:
            event, _, target = item.partition(":")
            if event in spec["keep_phase"]:
                continue
            if event in branch_events and event not in branches[case["effect"]]:
                phase = "reject"
            elif event == lost["event"] and phase in lost["allowed_from"]:
                phase = lost["to"]
            elif event == restore["event"] and phase == restore["from"]:
                if target in restore["allowed_targets"]:
                    phase = (
                        "reject"
                        if target == "applied" and case["effect"] != "formal_delivery"
                        else target
                    )
            else:
                phase = routes.get((phase, event), "reject")
            if phase == "reject":
                break
        check(phase == case["expected"], case["name"] + " 阶段不符")
        print("  " + case["name"] + " → " + phase)
    print("模拟阶段顺序核对通过，不代表已经执行或验收业务。")


def cases(rules):
    # 条件是互相独立的模拟输入，绝不把模拟值当作实际项目事实。
    tests = [
        ("撤销后再次唤醒", ["cancelled", "candidate_found"], "stop"),
        ("人工暂停后额度恢复", ["manual_hold", "candidate_found"], "wait_for_user"),
        ("截止已过", ["deadline_reached", "confirmed_gap"], "no_new_work"),
        ("另一台机器底本变动", ["untrusted_snapshot", "candidate_found"], "inspect_versions"),
        ("中断且副作用未知", ["unknown_outcome", "confirmed_gap"], "reconcile_effects"),
        ("重复唤醒", ["busy", "candidate_found"], "skip"),
        ("新宿主未绑定", ["unbound", "candidate_found"], "bind_locally"),
        ("临时休眠未到点", ["auto_wait"], "wait_until_probe"),
        ("换账号且预留策略依赖读数", ["quota_unconfirmed", "confirmed_gap"], "refresh_or_hold"),
        ("余量低于预留", ["quota_low", "candidate_found"], "wait_for_quota"),
        ("今日达到批次限制", ["daily_cap", "candidate_found"], "wait_next_day"),
        ("启动过于频繁", ["cooldown", "confirmed_gap"], "wait_until_due"),
        ("辅助身份接到正式合入", ["role_disallowed", "pending_delivery"], "hold_for_scope"),
        ("已合入未编译", ["pending_delivery", "candidate_found"], "finish_delivery"),
        ("辅助稿已写漏登", ["pending_indexes", "confirmed_gap"], "repair_indexes"),
        ("验收完成、队列未结案", ["pending_close", "candidate_found"], "close_existing_batch"),
        ("尚有书目阻塞", ["no_eligible_work"], "report_blockers"),
        ("全部验收完成", ["all_accepted"], "finish"),
        ("同范围有辅助稿", ["candidate_found"], "review_candidate"),
        ("确认没有覆盖", ["confirmed_gap"], "work_on_gap"),
        ("索引证据不足", [], "inspect_evidence"),
    ]
    for name, flags, want in tests:
        got = propose(rules, *flags)
        check(got == want, name + " 得到 " + got)
        print("  " + name + " → " + got)
    print("已核对", len(tests), "种模拟决策。仅检验规则优先级。")


def verify(root: Path, state: dict, profile: dict, policy: dict, manifest: dict) -> None:
    """Print the historical preflight summary for the verification CLI."""
    count = verify_snapshot(root, state, profile, policy, manifest)
    print("只读核对一致的文件数", count)
    print("队列、段落摘要、游标、台账、编译记录和辅助索引一致。未检验翻译语义或实际运行权限。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="可选，原书稿项目根目录。只对照，不写入")
    parser.add_argument("--cases", action="store_true", help="模拟决策表中的不同输入")
    args = parser.parse_args()
    auto = read(TRANSLATION_DIR / "automation.json")
    profile = read(TRANSLATION_DIR / "translation.json")
    state = read(TRANSLATION_DIR / "checkpoint.json")
    local = read(TRANSLATION_DIR / "binding.example.json")
    manifest = read(TRANSLATION_DIR / "project-files.json")
    check(state["definition"] == auto["definition"] == local["definition"], "定义不匹配")
    check(state["definition_revision"] == auto["revision"] == profile["revision"], "定义版本不匹配")
    check(state["protocol"] == auto["protocol"] == "0.1", "不支持的协议版本")
    check(state["control"]["mode"] == local["activation"] == "preview", "仅支持预览数据")
    rules = auto["protocol_rules"]
    if args.cases:
        cases(rules)
        simulate_transitions(rules)
    if args.project:
        verify(args.project, state, profile, auto["current_project_policy"], manifest)
    else:
        print("仅查看历史样本，未连接项目。")
    d, stop = state["domain"], state["stop"]
    f = d["formal"]
    n = state["next"]["when_reconciled_and_enabled"]
    flags = ["unknown_outcome"] if state["last_attempt"]["verify_before_replay"] else []
    first = propose(rules, *flags, "unbound")
    check(first == state["next"]["first_action"], "预期恢复顺序与规则不一致")
    check(n["candidate_ref"] == d["auxiliary"]["candidate_id"], "辅助批次引用错误")
    check(
        n["section"] == f["section"] and f["paragraph_count"] == n["protect_first_paragraphs"],
        "保护范围不符",
    )
    check(n["source_end_exclusive"] == f["next_section"], "停点不符")
    print("上次确认：", d["work"], f["section"], f["paragraph_count"], "段，增量编译有记录")
    print(
        "为何停止：",
        stop["observed"],
        "旧门控分类",
        stop["source_classification"],
        "根因",
        stop["root_cause"],
    )
    print("当前：只读预览。第一步", first, "，核对有无未登记结果。")
    print(
        "条件满足后的正式工作：",
        n["action"],
        n["candidate_ref"],
        "起于",
        n["source_start_inclusive"],
        "止于",
        n["source_end_exclusive"],
        "之前。",
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise SystemExit("预演停止：" + str(exc))
