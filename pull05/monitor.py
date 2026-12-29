"""Bind a local stop observer to one dispatch generation, never to the foreground app."""
from contextlib import closing
from pathlib import Path
import time

from kernel03.graph import require
from pull05.broker import Broker
from pull05 import codex_stop


def arm(home,event,*,probe_seconds=0,codex_home=None,brain=None):
    require(0<=probe_seconds<=300,"测试窗口应为 0–300 秒")
    with closing(Broker(home,event)) as b, b.transaction() as m:
        require(m["phase"]=="ready" and m["notify"]=="pending" and not b.blocked(),"只能在派发前绑定停止观察")
        watch={"generation":m["generation"],"thread":m["thread"],"host":m["host"],
               "probe_seconds":probe_seconds,"since":time.time()}
        if m["host"]=="codex":
            path=codex_stop.resolve(m["thread"],codex_home)
        else:
            root=Path(brain or Path.home()/".gemini/antigravity/brain").resolve(strict=True)
            path=root/m["thread"]/".system_generated/logs/transcript.jsonl"
            require(path.resolve(strict=True)==path,"对话记录路径无效")
        with path.open("rb") as f:
            watch["offset"]=f.seek(0,2)
        watch["path"]=str(path)
        m["watch"]=watch
        b.log("stop_armed",host=m["host"],generation=m["generation"])
    return watch


def arm_status(home,event):
    """Operator-only lab probe. Reobserve one outstanding lease without reissuing it."""
    from pull05.delivery import probe_notice
    with closing(Broker(home,event)) as b, b.transaction() as m:
        w=m["watch"]
        require(m["host"]=="codex" and m["phase"]=="claimed" and m["lease"] and
                w["generation"]==m["generation"] and w["thread"]==m["thread"] and
                w["probe_seconds"] and not w.get("continuation") and not b.blocked(),"不能追加状态观察")
        path=Path(w["path"])
        require(not codex_stop.sample(path,m["thread"],event,w["offset"]),"先处理已有停止")
        w.update(continuation=True,offset=path.stat().st_size,probe_seconds=300)
        b.log("status_probe_armed",generation=m["generation"])
    return probe_notice(event)


def check(b):
    m=b.meta()
    w=m.get("watch")
    if not w or w["generation"]!=m["generation"] or w["thread"]!=m["thread"]:
        return "unbound"
    if m["phase"] in ("paused","review","closed","checking"):
        return m["phase"]
    if w["host"]=="codex":
        proof=codex_stop.sample(Path(w["path"]),w["thread"],m["event"],w["offset"],
                                continuation=w.get("continuation",False))
        if proof:
            b.native_stop(w["thread"],w["generation"],proof)
            return "paused"
    return "watching"


def watch(home,event,seconds):
    require(seconds>0,"需要观察时长")
    end=time.monotonic()+seconds
    with closing(Broker(home,event)) as b:
        generation=b.meta()["generation"]
        while time.monotonic()<end:
            if b.meta()["generation"]!=generation:
                return {"observer":"superseded"}
            outcome=check(b)
            if outcome!="watching":
                return {"observer":outcome,**b.status()}
            time.sleep(0.25)
        return {"observer":"timeout_unconfirmed",**b.status()}


def button_window(b):
    """Lab only. Keep a real native tool call open without model polling or any submission."""
    m=b.meta()
    w=m.get("watch",{})
    if w.get("generation")!=m["generation"] or not w.get("probe_seconds"):
        return None
    end=time.monotonic()+w["probe_seconds"]
    while time.monotonic()<end:
        current=b.meta()
        if current["phase"]!="claimed" or current["generation"]!=m["generation"]:
            break
        time.sleep(0.25)
    return {"status":b.meta()["phase"],"next":"物理停止演示完毕。结束本轮，不提交、不重试。"}
