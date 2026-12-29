"""Bind a local stop observer to one dispatch generation, never to the foreground app."""

from contextlib import closing
from pathlib import Path
import time

from kernel03.graph import require
from pull05.broker import Broker
from pull05 import codex_stop


def arm(
    home,
    event,
    *,
    probe_seconds=0,
    codex_home=None,
    brain=None,
    channel=None,
    review_only=False,
    desktop_source=None,
):
    require(0 <= probe_seconds <= 300, "测试窗口应为 0–300 秒")
    with closing(Broker(home, event)) as b, b.transaction() as m:
        require(
            m["phase"] == "ready" and m["notify"] == "pending" and not b.blocked(),
            "只能在派发前绑定停止观察",
        )
        require(
            channel is None or (m["host"] == "codex" and channel in ("hook", "dual")),
            "通道配置无效",
        )
        require(not (review_only and probe_seconds), "业务核校不能使用等待演示")
        watch = {
            "generation": m["generation"],
            "thread": m["thread"],
            "host": m["host"],
            "probe_seconds": probe_seconds,
            "since": time.time(),
            "channel": channel,
            "review_only": review_only,
        }
        if desktop_source is not None:
            from pull05.delivery import UUID

            require(
                channel == "hook"
                and review_only
                and codex_home
                and UUID.fullmatch(desktop_source)
                and desktop_source != m["thread"],
                "定向消息需要不同的来源和目标、指定个人区及独立钩子模式",
            )
            watch["desktop_source"] = desktop_source
        if m["host"] == "codex":
            path = codex_stop.resolve(m["thread"], codex_home)
        else:
            root = Path(brain or Path.home() / ".gemini/antigravity/brain").resolve(strict=True)
            path = root / m["thread"] / ".system_generated/logs/transcript.jsonl"
            require(path.resolve(strict=True) == path, "对话记录路径无效")
        with path.open("rb") as f:
            watch["offset"] = f.seek(0, 2)
        watch["path"] = str(path)
        m["watch"] = watch
        b.log(
            "stop_armed",
            host=m["host"],
            generation=m["generation"],
            channel=channel,
            review_only=review_only,
        )
    return watch


def _readiness_only(records, thread, turn):
    """An operator's separate, interrupted readiness message cannot stop or resume a work order."""
    from pull05.delivery import UUID

    if not isinstance(turn, str) or not UUID.fullmatch(turn):
        return False
    seen = []
    for kind, item in records:
        if item.get("turn_id", turn) != turn or item.get("thread_id", thread) != thread:
            return False
        if kind == "turn_context" or (kind == "event_msg" and item.get("type") == "token_count"):
            continue
        if (
            kind == "response_item"
            and item.get("type") == "message"
            and item.get("role") in ("user", "developer")
        ):
            continue
        if kind != "event_msg" or item.get("turn_id") != turn:
            return False
        action = item.get("type")
        if action == "item_completed":
            msg = item.get("item", {})
            content = msg.get("content", [])
            if not (
                item.get("thread_id") == thread
                and msg.get("type") == "UserMessage"
                and len(content) == 1
                and content[0].get("type") == "text"
                and content[0].get("text", "").strip() == "可以开始"
            ):
                return False
        if action == "turn_aborted" and item.get("reason") != "interrupted":
            return False
        seen.append(action)
    return seen == ["task_started", "item_completed", "turn_aborted"]


def reread(home, event, *, desktop_source=None, desktop_target=None, readiness_turn=None):
    """One supplementary reading on a live lease after a normally completed first pass."""
    from pull05.delivery import codex_queue

    with closing(Broker(home, event)) as b, b.transaction() as m:
        w = m["watch"]
        require(
            m["host"] == "codex"
            and m["phase"] == "confirmed"
            and m["lease"]
            and w["generation"] == m["generation"]
            and w["thread"] == m["thread"]
            and w.get("channel") in ("hook", "dual")
            and w.get("review_only")
            and not w.get("continuation")
            and not b.blocked()
            and b.sql.execute("SELECT 1 FROM delivery WHERE kind='review_progress'").fetchone(),
            "仅可对同一未交付领取追加一次校勘",
        )
        if desktop_source or desktop_target or w.get("desktop_source"):
            import os
            from pull05.delivery import desktop_reading

            require(
                desktop_source
                and desktop_source == w.get("desktop_source") == os.environ.get("CODEX_THREAD_ID")
                and desktop_target == m["thread"]
                and w["channel"] == "hook"
                and m["notify"] == "delivered"
                and os.environ.get("CODEX_HOME")
                and codex_stop.resolve(desktop_target, os.environ["CODEX_HOME"]) == Path(w["path"]),
                "定向追加校勘需要原登录区、原来源和原目标",
            )
        path = Path(w["path"])
        with path.open("rb") as stream:
            stream.seek(w["offset"])
            ends = []
            tail = []
            for line in stream:
                kind, item = codex_stop._record(line)
                if readiness_turn and (
                    tail
                    or (
                        kind == "event_msg"
                        and item.get("type") == "task_started"
                        and item.get("turn_id") == readiness_turn
                    )
                ):
                    tail.append((kind, item))
                    continue
                if kind == "event_msg" and item.get("type") in (
                    "task_started",
                    "task_complete",
                    "turn_aborted",
                ):
                    ends.append((item["type"], item.get("turn_id")))
            if readiness_turn:
                require(
                    desktop_source
                    and readiness_turn not in {t for _, t in ends}
                    and _readiness_only(tail, m["thread"], readiness_turn),
                    "无法确认独立就绪消息",
                )
            if desktop_source and len(ends) == 4:
                previous = ends[0][1]
                require(
                    previous
                    and previous != w["turn"]
                    and ends[:2] == [("task_started", previous), ("task_complete", previous)],
                    "前置通知轮次异常",
                )
                ends = ends[2:]
            require(
                ends == [("task_started", w["turn"]), ("task_complete", w["turn"])],
                "未确认原轮正常结束",
            )
            w.update(continuation="review", offset=stream.tell(), previous_turn=w.pop("turn"))
        b.log("second_reading", turn=w["previous_turn"], generation=m["generation"])
    if desktop_source:
        return {
            "status": "desktop_pending",
            "thread": desktop_target,
            "message": desktop_reading(event),
        }
    return codex_queue(m["thread"], event, home, reading=True)


def arm_status(home, event):
    """Operator-only lab probe. Reobserve one outstanding lease without reissuing it."""
    from pull05.delivery import probe_notice

    with closing(Broker(home, event)) as b, b.transaction() as m:
        w = m["watch"]
        require(
            m["host"] == "codex"
            and m["phase"] == "claimed"
            and m["lease"]
            and w["generation"] == m["generation"]
            and w["thread"] == m["thread"]
            and w["probe_seconds"]
            and not w.get("channel")
            and not w.get("continuation")
            and not b.blocked(),
            "不能追加状态观察",
        )
        path = Path(w["path"])
        require(not codex_stop.sample(path, m["thread"], event, w["offset"]), "先处理已有停止")
        w.update(continuation=True, offset=path.stat().st_size, probe_seconds=300)
        b.log("status_probe_armed", generation=m["generation"])
    return probe_notice(event)


def check(b):
    m = b.meta()
    w = m.get("watch")
    if not w or w["generation"] != m["generation"] or w["thread"] != m["thread"]:
        return "unbound"
    if w.get("channel") == "hook":
        return "hook_only"
    paired = (
        m["phase"] == "paused"
        and w.get("channel") == "dual"
        and (m.get("stop", {}).get("proof", {}).get("source") == "codex.Interrupt")
    )
    if m["phase"] in ("paused", "review", "closed", "checking") and not paired:
        return m["phase"]
    if w["host"] == "codex":
        proof = codex_stop.sample(
            Path(w["path"]),
            w["thread"],
            m["event"],
            w["offset"],
            continuation=w.get("continuation", False),
        )
        if proof:
            proof["received"] = time.time()
            b.native_stop(w["thread"], w["generation"], proof)
            return "paused"
    return "watching"


def watch(home, event, seconds):
    require(seconds > 0, "需要观察时长")
    end = time.monotonic() + seconds
    with closing(Broker(home, event)) as b:
        generation = b.meta()["generation"]
        while time.monotonic() < end:
            if b.meta()["generation"] != generation:
                return {"observer": "superseded"}
            outcome = check(b)
            if outcome != "watching":
                return {"observer": outcome, **b.status()}
            time.sleep(0.25)
        return {
            "observer": "missing_rollout"
            if b.meta()["phase"] == "paused"
            else "timeout_unconfirmed",
            **b.status(),
        }


def button_window(b):
    """Lab only. Keep a real native tool call open without model polling or any submission."""
    m = b.meta()
    w = m.get("watch", {})
    if w.get("generation") != m["generation"] or not w.get("probe_seconds"):
        return None
    end = time.monotonic() + w["probe_seconds"]
    while time.monotonic() < end:
        current = b.meta()
        if current["phase"] != "claimed" or current["generation"] != m["generation"]:
            break
        time.sleep(0.25)
    return {"status": b.meta()["phase"], "next": "物理停止演示完毕。结束本轮，不提交、不重试。"}
