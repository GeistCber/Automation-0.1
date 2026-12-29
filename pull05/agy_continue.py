"""Operator-only actions for an isolated Antigravity stop test."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sys
import time

from kernel03.graph import require
from pull05.broker import Broker
from pull05.delivery import notice


_RESTART = (
    "[Notice] All your subagents and background tasks have been stopped due to server restart. "
    "If you want a subagent to continue working, "
    "it needs to be revived by sending it a new message. "
    "If resuming work, please check on status and restart as needed."
)
_PREAMBLE = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
    "It is provided by the system as important information to pay attention to.\n\n"
)


def _restart_notice(step, body, index):
    """One informational record immediately after the signed-off test prompt."""
    if (
        index is None
        or type(step.get("step_index")) is not int
        or step["step_index"] != index + 1
        or step.get("source") != "SYSTEM"
        or step.get("status") != "DONE"
        or body.count("[Message]") != 1
    ):
        return False
    envelope = body.rsplit("<SYSTEM_MESSAGE>\n", 1)
    return (
        len(envelope) == 2
        and envelope[0] in ("", _PREAMBLE)
        and re.fullmatch(
            r"\[Message\] timestamp=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ sender=system "
            r"priority=MESSAGE_PRIORITY_LOW content="
            + re.escape(_RESTART)
            + r"\n</SYSTEM_MESSAGE>",
            envelope[1].rstrip(),
        )
        is not None
    )


INSTRUCTION = (
    "从第 11 行原样连续摘录 latin、chinese 各 5–45 字符，保留 OCR 拼写和标点。"
    "同一客户端调用一次 progress，arguments 为 event、token、整数 line=11、latin、chinese。"
    "随后在窗口逐句仔细核校第 11、12 行词义、句法和编号，保留编号疑点。"
    "不提交、不调用 stop、不睡眠、不轮询、不写文件、不重试。"
)


def continuation_prompt(event):
    notice(event)  # Validate the id. Never dispatch the original notification again.
    return (
        "Automation 0.5 原单补充说明 " + event + "。上次额度不足，原单尚未领取。"
        "本次用同一专用副本的停止测试客户端，取代上次只领取并等待 180 秒的演示。"
        "用此前停止测试约定的 UTF-8 标准输入 JSON 客户端先调用一次 claim，"
        "根据返回的 view 复述记忆并调用一次 confirm。不要展示令牌。"
        "确认成功后在本窗口报告已开始核校，再依照 instruction 逐项执行。"
        "工作单中的提交提示不适用，本次禁用 submit。失败直接结束。" + INSTRUCTION
    )


def reread_prompt(event):
    notice(event)
    return (
        "Automation 0.5 同单追加校勘 "
        + event
        + "。仅在这张已确认的副本上继续原许可，沿用刚才的客户端和令牌，"
        "不要展示令牌，不得 claim、confirm、submit、stop、resume、"
        "写文件、访问其他目录、等待或重试。"
        "先从第12行选一组原样的拉丁文和中文连续短引，各5至45字符，调用 progress 验证。"
        "命中后立刻在本窗输出“追加校勘已开始，现在可点取消”。随后做详细逐句校勘。"
        "按原次序核对第12行的量词、否定、编号证据、例外、结尾，再核第11行的让步、主语、危险、用途和结论。"
        "每项都先分别调用一次 progress 核验不重复的连续原文和中译短引，每次只核对一处，不批处理。"
        "逐项在窗口报告语法分析、译义和依据，把OCR原样和推测分开，保留编号疑点。"
        "若令牌不可用、工具失败或用户中止，立即结束。无中断则完成校勘后自然结束。"
    )


def alignment_prompt(event):
    notice(event)
    return (
        "Automation 0.5 原单句法与译文对应校勘 "
        + event
        + "。继续同一张已确认副本，沿用原许可和客户端。"
        "只对第11、12行作分句对照，整理供复核的两套断句方案。"
        "不要展示令牌，禁止 claim、confirm、submit、stop、resume、"
        "修改文件、访问其它目录、等待或重试。"
        "先在第11行选择一对原样连续短引，拉丁文和中文各5至45字符，用 progress 核对。"
        "命中后在本窗立即显示“分句对照已开始”。按原文顺序分别核对让步与转折、主语与代词、"
        "真伪和善恶的并列结构、信仰与日常行为的例外、答辩与梗概互指、末句两项判断的施受关系。"
        "每处使用一组独立而不重复的 progress 短引，先报告对应语段，再说明两种断句的语义得失，"
        "注明省译、增译与仍待核实的字形，保留第12行编号疑点。令牌不可用、工具失败或用户取消立即结束。"
    )


def _segment(path, offset):
    with path.open("rb") as f:
        require(type(offset) is int and 0 <= offset <= f.seek(0, 2), "对话记录已截断")
        if offset:
            f.seek(offset - 1)
            require(f.read(1) == b"\n", "对话游标无效")
        return f.read()


def _message(raw, prompt, *, original=False):
    """Match one system delivery and reject any other user or Sidecar turn."""
    require(raw.endswith(b"\n"), "对话记录不完整")
    expected = (
        " sender=system priority=MESSAGE_PRIORITY_HIGH content=" + prompt + "\n</SYSTEM_MESSAGE>"
    )
    match = None
    after_prompt = False
    for line in raw.splitlines():
        step = json.loads(line)
        require(
            type(step) is dict and step.get("type") and step["type"] != "USER_INPUT",
            "存在其他用户轮次或无效记录",
        )
        kind = step["type"]
        can_skip = after_prompt
        after_prompt = False
        if kind == "SYSTEM_MESSAGE":
            body = step.get("content", "")
            require(isinstance(body, str), "系统消息格式无效")
            if "[Message]" not in body:
                continue
            if can_skip and _restart_notice(step, body, match):
                continue
            idx = step.get("step_index")
            require(
                match is None
                and type(idx) is int
                and idx >= 0
                and body.count("[Message]") == 1
                and "\n[Message] " in body
                and body.rstrip().endswith(expected),
                "通知不匹配或重复",
            )
            match = idx
            after_prompt = not original
        elif original:
            raise ValueError("原通知后已有其他工作，需先对账")
    require(match is not None, "未找到指定通知")
    return match


def _path(w):
    path = Path(w["path"])
    require(
        path.resolve(strict=True) == path
        and path.stat().st_nlink == 1
        and path.parts[-4:] == (w["thread"], ".system_generated", "logs", "transcript.jsonl"),
        "原窗记录路径不匹配",
    )
    return path


def prepare(home, event, thread, generation):
    """Trusted operator entry after quota confirmation. Never emit, resume or claim."""
    prompt = continuation_prompt(event)
    with closing(Broker(home, event)) as b, b.transaction() as m:
        w = m.get("watch", {})
        target = ("antigravity", thread, generation)
        require(
            type(generation) is int
            and (m["host"], m["thread"], m["generation"]) == target
            and (w.get("host"), w.get("thread"), w.get("generation")) == target,
            "会话或代次不符",
        )
        require(
            m["phase"] == "ready"
            and m["claims"] == 0
            and m["lease"] is None
            and m["notify"] in ("sidecar_queued", "sending", "sent_unconfirmed", "delivered")
            and not b.blocked()
            and not any(k in m for k in ("stop", "ack", "answer", "candidate")),
            "仅允许已投递、尚未领取且未停止的原单",
        )
        require(
            w.get("probe_seconds") == 180
            and "agy_continuation" not in w
            and not b.sql.execute(
                "SELECT 1 FROM delivery WHERE kind='agy_continue_prepared'"
            ).fetchone(),
            "缺少原停止演示或已经准备过补充指令",
        )
        state = b.rt.state()
        require(
            state["mode"] == "running"
            and state["stage"] == "model"
            and state["pending"]["status"] == "ready"
            and state["rev"] == m["revision"]
            and b.seed["base"]["batch"]["id"] == "resp-4/D054/L11-12",
            "原工作单已变化",
        )
        b.check_material()
        raw = _segment(_path(w), w["offset"])
        step = _message(raw, notice(event), original=True)
        proof = {
            "event": event,
            "generation": generation,
            "thread": thread,
            "original_step": step,
            "offset": w["offset"] + len(raw),
            "original_sha256": hashlib.sha256(raw).hexdigest(),
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "original_instruction": m["instruction"],
            "probe_seconds": w["probe_seconds"],
        }
        w.update(agy_continuation=proof, probe_seconds=0)
        m["instruction"] = INSTRUCTION
        b.log("agy_continue_prepared", **proof)
    return {"prompt": prompt, "event": event, "generation": generation}


def continuation_turn(path, w, event):
    """Return only an observed clarification step. Ambiguity requires reconciliation."""
    try:
        c = w["agy_continuation"]
        if (
            w["host"] != "antigravity"
            or w["probe_seconds"] != 0
            or Path(path) != _path(w)
            or (c["event"], c["generation"], c["thread"]) != (event, w["generation"], w["thread"])
        ):
            return None
        prompt = continuation_prompt(event)
        raw = _segment(Path(path), w["offset"])
        cut = c["offset"] - w["offset"]
        if not (
            0 < cut < len(raw)
            and hashlib.sha256(raw[:cut]).hexdigest() == c["original_sha256"]
            and hashlib.sha256(prompt.encode()).hexdigest() == c["prompt_sha256"]
            and _message(raw[:cut], notice(event), original=True) == c["original_step"]
        ):
            return None
        extra = w.get("agy_reread")
        split = extra["offset"] - w["offset"] if extra is not None else len(raw)
        if not cut < split <= len(raw):
            return None
        current = _message(raw[cut:split], prompt)
        if current <= c["original_step"]:
            return None
        if extra is None:
            return "step-" + str(current)
        if (
            not extra.get("sent_at")
            or "step-" + str(current) != extra["prior_turn"]
            or hashlib.sha256(raw[:split]).hexdigest() != extra["prior_sha256"]
        ):
            return None
        alignment = w.get("agy_alignment")
        end = alignment["offset"] - w["offset"] if alignment else len(raw)
        if not split < end <= len(raw):
            return None
        index = _message(raw[split:end], reread_prompt(event))
        if not index > extra["final_step"] > current:
            return None
        if not alignment:
            return "step-" + str(index)
        if (
            not alignment.get("sent_at")
            or end == len(raw)
            or extra.get("turn") != alignment["prior_turn"]
            or extra["turn"] != "step-" + str(index)
            or hashlib.sha256(raw[:end]).hexdigest() != alignment["prior_sha256"]
        ):
            return None
        step = _message(raw[end:], alignment_prompt(event))
        if step > alignment["final_step"] > index:
            return "step-" + str(step)
    except (KeyError, TypeError, ValueError, OSError):
        return None
    return None


def _confirmed(b, m, thread, generation):
    w = m["watch"]
    require(
        (m["host"], m["thread"], m["generation"]) == ("antigravity", thread, generation)
        and m["phase"] == "confirmed"
        and m["claims"] == 1
        and m["lease"]
        and not b.blocked()
        and not any(k in m for k in ("stop", "answer", "candidate"))
        and m.get("clarification_attempted")
        and w.get("agy_continuation")
        and b.seed["base"]["batch"]["id"] == "resp-4/D054/L11-12",
        "需要已核实的同代次原领取，禁止改派或恢复",
    )
    state = b.rt.state()
    require(
        state["stage"] == "model"
        and state["mode"] == "running"
        and state["rev"] == m["revision"]
        and state["pending"]["status"] == "issued",
        "运行状态不允许追加校勘",
    )
    b.check_material()
    return w


def prepare_reread(home, event, thread, generation, *, alignment=False):
    """Only after a completed review turn; keep the exact lease and generation."""
    with closing(Broker(home, event)) as b, b.transaction() as m:
        w = _confirmed(b, m, thread, generation)
        key = "agy_alignment" if alignment else "agy_reread"
        prior = w.get("agy_reread", {}).get("turn")
        entries = (
            json.loads(r[0])
            for r in b.sql.execute("SELECT detail FROM delivery WHERE kind='review_progress'")
        )
        require(
            key not in w
            and (not alignment or prior)
            and any(
                entry.get("generation") == generation
                and (not alignment or entry.get("turn") == prior)
                for entry in entries
            ),
            "未核对原引文或已追加过校勘",
        )
        path = _path(w)
        raw = _segment(path, w["offset"])
        turn = continuation_turn(path, w, event)
        require(
            turn and (not alignment or turn == prior) and raw == _segment(path, w["offset"]),
            "前轮记录变化或无法定位原通知",
        )
        final = json.loads(raw.splitlines()[-1])
        require(
            final.get("type") == "PLANNER_RESPONSE"
            and final.get("status") == "DONE"
            and final.get("source") == "MODEL"
            and not final.get("tool_calls")
            and type(final.get("step_index")) is int
            and final["step_index"] > int(turn[5:])
            and isinstance(final.get("content"), str)
            and final["content"].strip(),
            "未看到前轮的完整答复，不能追加",
        )
        w[key] = dict(
            prior_turn=turn,
            prior_sha256=hashlib.sha256(raw).hexdigest(),
            final_step=final["step_index"],
            offset=w["offset"] + len(raw),
            prepared_at=time.time(),
        )
        b.log(key + "_prepared", generation=generation, previous=turn)


def take_reread(home, thread, event, *, alignment=False):
    """Sidecar consumes the operator's one-use permission. Uncertain sends never retry."""
    with closing(Broker(home, event)) as b, b.transaction() as m:
        w = _confirmed(b, m, thread, 1)
        key = "agy_alignment" if alignment else "agy_reread"
        require(key in w and alignment == ("agy_alignment" in w), "本次入口与获准的校勘轮次不符")
        extra = w[key]
        if alignment:
            from pull05.hook import registered_stop

            require(registered_stop(b.home, m), "未匹配到本次原单停止钩子")
        now = time.time()
        require(
            not extra.get("sent_at") and 0 <= now - extra["prepared_at"] < 120,
            "追加校勘已尝试或已过期",
        )
        raw = _segment(_path(w), w["offset"])
        require(
            len(raw) + w["offset"] == extra["offset"]
            and hashlib.sha256(raw).hexdigest() == extra["prior_sha256"],
            "会话有新活动或旧记录发生变化",
        )
        extra["sent_at"] = now
        b.log(key + "_sending", generation=m["generation"])
        return (alignment_prompt if alignment else reread_prompt)(event)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("op", choices=["prepare", "reread", "alignment"])
    parser.add_argument(
        "--window-ready", action="store_true", help="用户已确认本轮可在原窗点击取消"
    )
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument("--thread", required=True)
    parser.add_argument("--generation", type=int, required=True)
    parser.add_argument(
        "--send", action="store_true", help="仅向已核实的独立 Sidecar 提交一次补充说明"
    )
    parser.add_argument(
        "--quota-confirmed",
        action="store_true",
        required=True,
        help="操作者已确认当前账号额度恢复，未确认禁止准备",
    )
    args = parser.parse_args(argv)
    alignment = args.op == "alignment"
    reading = alignment or args.op == "reread"
    require(not alignment or args.window_ready, "分句对照须单独确认原窗就绪")
    require(
        args.generation == 1 and (not reading or args.send), "仅限原代次，追加校勘需指定 --send"
    )
    if args.send:
        import sqlite3
        from pull05.delivery import signal

        dbfile = (args.home / "sidecar05.sqlite3").resolve(strict=True)
        with closing(sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True)) as db:
            require(
                db.execute("SELECT thread,phase FROM app").fetchone() == (args.thread, "listening")
                and db.execute("SELECT status FROM notices WHERE event=?", (args.event,)).fetchone()
                == ("sent_unconfirmed",)
                and db.execute(
                    "SELECT status FROM notices WHERE event=?", ("continue/" + args.event,)
                ).fetchone()
                == (("sent_unconfirmed",) if reading else None)
                and db.execute(
                    "SELECT status FROM notices WHERE event=?", ("reread/" + args.event,)
                ).fetchone()
                == (("sent_unconfirmed",) if alignment else None)
                and not db.execute(
                    "SELECT 1 FROM notices WHERE event=? OR status IN ('pending','sending')",
                    ("alignment/" + args.event,),
                ).fetchone(),
                "原投递或测试 Sidecar 绑定不满足补充条件",
            )
        if reading:
            if alignment:
                from pull05.hook import registered_stop

                with closing(Broker(args.home, args.event)) as b:
                    require(
                        registered_stop(b.home, b.meta()), "分句对照前须先核实同一工作单的停止钩子"
                    )
            prepare_reread(args.home, args.event, args.thread, args.generation, alignment=alignment)
            return {"event": args.event, args.op: signal(args.home, args.op + "/" + args.event)}
        prepare(args.home, args.event, args.thread, args.generation)
        return {"event": args.event, "clarification": signal(args.home, "continue/" + args.event)}
    return prepare(args.home, args.event, args.thread, args.generation)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        sys.exit("未准备补充指令 · " + str(exc))
