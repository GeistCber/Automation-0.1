"""设计样本的离线预演。只读 JSON 与可选的项目文件，不接入宿主或执行书稿脚本。"""
import argparse
import hashlib
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def check(condition, what):
    if not condition:
        raise ValueError(what)


def canonical_digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def resolve(root, relative):
    path = (root / relative).resolve()
    check(root in path.parents, "项目外引用")
    return path


def propose(rules, *flags):
    """只演算第一个匹配的建议，任何结果都不是执行许可。"""
    rows = rules["dispatch_checks"]
    check(set(flags) <= {name for name, _ in rows}, "存在未声明的条件")
    return next((action for name, action in rows if name in flags), rules["no_match"])


def simulate_transitions(rules):
    # 只检验阶段与角色的顺序，模拟的确认事件假定已有回执。不会产生真实回执。
    spec = read(BASE / rules["transitions"])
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
                    phase = "reject" if target == "applied" and case["effect"] != "formal_delivery" else target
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
        ("索引证据不足", [], "inspect_evidence")
    ]
    for name, flags, want in tests:
        got = propose(rules, *flags)
        check(got == want, name + " 得到 " + got)
        print("  " + name + " → " + got)
    print("已核对", len(tests), "种模拟决策。仅检验规则优先级。")


def verify(root, state, profile, policy, manifest):
    root = root.resolve(strict=True)
    refs = {k: resolve(root, v) for k, v in state["refs"].items()}
    files = {refs[k]: digest for k, digest in state["file_sha256"].items()}
    files[refs["queue"]] = state["queue_observation"]["snapshot_queue_sha256"]
    for group in ["rules", "reference_implementation", "domain_tools", "snapshot_indexes"]:
        files.update({resolve(root, name): checksum for name, checksum in manifest[group].items()})
    changed = []
    for path, digest in files.items():
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            changed.append(str(path.relative_to(root)))
    check(not changed, "与示例快照不同或缺失，请先检查版本，勿覆盖现稿：" + "、".join(changed))
    print("只读核对一致的文件数", len(files))
    q = read(refs["queue"])
    check(not any(t["status"] == "in_progress" for t in q["tasks"]), "队列有未结案任务")
    pending = sorted((t for t in q["tasks"] if t["status"] == "pending"), key=lambda t: t["priority"])
    check([t["id"] for t in pending] == state["queue_observation"]["pending_in_order"], "候选顺序不同")
    check(pending[0]["id"] == state["next"]["when_reconciled_and_enabled"]["task_id"], "首选候选任务变化")
    check(pending[0]["book_json"] == state["refs"]["book"], "正式书稿路径变化")
    check(pending[0]["retries"] == state["queue_observation"]["first_task_retries"], "任务失败计数变化")
    check(q["budget"]["default_lease_minutes"] == policy["lease_minutes"], "租约时长变化")
    check(q["budget"]["max_retries_per_task"] == policy["max_retries_per_task"], "重试上限变化")
    for name in ["max_sections_per_run", "max_source_pages_per_run"]:
        check(q["budget"][name] == profile["work_unit"][name], "工作量边界变化")
    book = read(refs["book"])
    formal = state["domain"]["formal"]
    check(resolve(root, book["source"]) == refs["source"], "底本引用变化")
    check(canonical_digest(book["cursor"]) == formal["cursor_sha256"], "游标变化")
    check(canonical_digest(book["glossary"]) == formal["glossary_sha256"], "术语变化")
    check(book["cursor"]["last"].endswith(formal["last_suffix"]), "上段末句变化")
    check(book["cursor"]["next"].startswith(formal["next_heading"]), "下段起点变化")
    ix, = [i for i, s in enumerate(book["outline"]) if s["id"] == formal["section"]]
    segments = book["outline"][ix]["paragraphs"]
    check(len(segments) == formal["paragraph_count"], "段数变化")
    check(book["outline"][ix+1]["id"] == formal["next_section"], "下一章节变化")
    digest = canonical_digest(segments)
    ledger = read(refs["ledger"])["accepted_tasks"][state["last_confirmed"]["last_merge_id"]]
    check(digest == formal["paragraphs_sha256"] == ledger["result_section_sha256"], "正式段落与合并台账有差异")
    rec = read(refs["compile_record"])
    for key in ["book", "source"]:
        check(rec[key + "_sha256"] == files[refs[key]], "编译输入变化")
    for key in ["docx", "pdf", "chapter_table"]:
        check(rec["outputs"][refs[key].name] == files[refs[key]], "编译产物变化")
    aux = state["domain"]["auxiliary"]
    compare = refs[aux["candidate_id"]]
    check(compare.name in refs["aux_index"].read_text(encoding="utf-8-sig"), "辅助稿索引未命中")
    page_map = refs["aux_pages"].read_text(encoding="utf-8-sig").splitlines()
    first, last = (int(x[2:]) for x in aux["candidate_pages"])
    for page in range(first, last + 1):
        check(any(line.startswith(f"PA{page}\t") and compare.name+":" in line for line in page_map), "辅助稿页码未命中")
    print("队列、段落摘要、游标、台账、编译记录和辅助索引一致。未检验翻译语义或实际运行权限。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="可选，原书稿项目根目录。只对照，不写入")
    parser.add_argument("--cases", action="store_true", help="模拟决策表中的不同输入")
    args = parser.parse_args()
    auto = read(BASE / "automation.json")
    profile = read(BASE / "translation.json")
    state = read(BASE / "checkpoint.json")
    local = read(BASE / "binding.example.json")
    manifest = read(BASE / "project-files.json")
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
    check(n["section"] == f["section"] and f["paragraph_count"] == n["protect_first_paragraphs"], "保护范围不符")
    check(n["source_end_exclusive"] == f["next_section"], "停点不符")
    print("上次确认：", d["work"], f["section"], f["paragraph_count"], "段，增量编译有记录")
    print("为何停止：", stop["observed"], "旧门控分类", stop["source_classification"], "根因", stop["root_cause"])
    print("当前：只读预览。第一步", first, "，核对有无未登记结果。")
    print("条件满足后的正式工作：", n["action"], n["candidate_ref"], "起于", n["source_start_inclusive"], "止于", n["source_end_exclusive"], "之前。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise SystemExit("预演停止：" + str(exc))
