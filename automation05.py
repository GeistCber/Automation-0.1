"""Automation 0.5. No arguments: a temporary offline event demonstration."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from jobs.review03 import safe_home
from kernel03.graph import require
from pull05 import mcp
from pull05.broker import Broker, create, dbpath
from pull05.delivery import codex_queue, signal, primer, notice
from pull05.events import Inbox, demo
from pull05.monitor import arm, button_window, watch


def session(host):
    names = (["CODEX_THREAD_ID"] if host=="codex" else
             ["ANTIGRAVITY_CONVERSATION_ID","ANTIGRAVITY_AGENT_ID","AGENT_CONVERSATION_ID"])
    return next((os.environ[k] for k in names if os.environ.get(k)),None)


def tools(home,host):
    def handle(name,args):
        with closing(Broker(home,args["event"])) as b:
            target=session(host)
            require(target is not None,"宿主未提供会话 ID，不能从该入口领取")
            if name=="claim":
                require(b.meta()["notify"]!="pending","事件尚未触发")
            result=b.handle(name,args,host,target)
            if name=="claim":
                return button_window(b) or result
            if name=="status" and b.meta().get("watch",{}).get("continuation"):
                with b.transaction() as m:
                    if m["phase"]!="claimed" or m.get("status_probe") or m["watch"]["generation"]!=m["generation"]:
                        return result
                    m["status_probe"]=True
                    b.log("status_probe",generation=m["generation"])
                return button_window(b) or result
            return result
    return handle


def notification_key(box,b):
    m=b.meta()
    if m["generation"]==1:
        return m["event"]
    return box.put("resume/"+m["event"]+"/"+str(m["generation"]),"manual",
                   {"event":m["event"],"host":m["host"],"thread":m["thread"]})


def wake(home,event,*,desktop_target=None):
    def send(host,thread,eid):
        source=broker.meta().get("watch",{}).get("desktop_source")
        if desktop_target is not None or source:
            require(host=="codex" and thread==desktop_target and source and source==session("codex"),
                    "定向消息来源或目标不匹配")
            return {"status":"desktop_pending","thread":thread}
        if host=="codex":
            return codex_queue(thread,eid,home)
        with closing(sqlite3.connect((home/"sidecar05.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
            require(db.execute("SELECT thread,phase FROM app").fetchone()==(thread,"listening"),"专用会话未绑定")
        status=signal(home,eid,generation=broker.meta()["generation"])
        return {"status":"sidecar_queued" if status=="pending" else status}
    with closing(Broker(home,event)) as broker:
        return broker.notify(send)


def issue(home,event,*,desktop_target=None):
    with Inbox(home/"inbox05.sqlite3") as box, closing(Broker(home,event)) as b:
        if b.blocked() or b.meta()["phase"]!="ready":
            return {"event":event,"delivery":"suppressed"}
        if not reserve_thread(box,home,b.meta()):
            return {"event":event,"delivery":"busy_deferred"}
        ticket=notification_key(box,b)
        if not box.take(ticket):
            return {"event":event,"delivery":"deferred_or_already_dispatched"}
        return {"event":event,"ticket":ticket,"delivery":wake(home,event,desktop_target=desktop_target)}


def reserve_thread(box,home,m):
    """Keep another task queued while this prototype has unresolved work on the same thread."""
    if m["generation"]==1 and box.get(m["event"])["due"]>time.time():
        return True  # take() defers future events without occupying the thread
    with box.db:
        box.db.execute("BEGIN IMMEDIATE")
        box.db.execute("CREATE TABLE IF NOT EXISTS occupied(thread TEXT PRIMARY KEY,event TEXT)")
        row=box.db.execute("SELECT event FROM occupied WHERE thread=?",(m["thread"],)).fetchone()
        if row and row[0]!=m["event"]:
            file=dbpath(home,row[0])
            with closing(sqlite3.connect(file.as_uri()+"?mode=ro",uri=True)) as db:
                prior=json.loads(db.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])
            if prior["thread"]==m["thread"] and prior["phase"] not in ("paused","review","closed"):
                return False
        box.db.execute("INSERT OR REPLACE INTO occupied VALUES(?,?)",(m["thread"],m["event"]))
        return True


def follow(home,parent,host,thread,instruction):
    m=parent.meta()
    require(m["phase"]=="review" and parent.rt.state()["stage"]=="human","前序本地验收未完成")
    source={"event":m["event"],"candidate":m["candidate"],"host":m["host"],
            "scope":"local_checks_only","batch":m["answer"]["batch"]}
    with Inbox(home/"inbox05.sqlite3") as box:
        event=box.put("verified/"+m["event"],"result",
                      {"predecessor":source,"host":host,"thread":thread,"instruction":instruction})
    create(home,host,thread,instruction=instruction,event=event,predecessor=source)
    return issue(home,event)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("op",nargs="?",default="demo",choices=(
        "demo agent mcp prime emit hook-spec wake watch wait list status report pause resume correct verify decide audit").split())
    p.add_argument("--home", type=Path)
    p.add_argument("--host",choices=["codex","antigravity"])
    p.add_argument("--thread")
    p.add_argument("--event")
    p.add_argument("--key")
    p.add_argument("--text",default="")
    p.add_argument("--turn")
    p.add_argument("--then-host",choices=["codex","antigravity"])
    p.add_argument("--then-thread")
    p.add_argument("--choice",choices=["approve","reject"])
    p.add_argument("--token")
    p.add_argument("--trigger",choices=["external","manual","result","timer"],default="external")
    p.add_argument("--due",type=float)
    p.add_argument("--send",action="store_true")
    p.add_argument("--watch-seconds",type=int,default=0)
    p.add_argument("--stop-channel",choices=("hook","dual"))
    p.add_argument("--review-only",action="store_true",help="真实核校实验，禁止提交候选")
    p.add_argument("--probe-seconds",type=int,default=0,help="仅供测试原窗按钮，领取后保持命令在途，不执行核校")
    p.add_argument("--codex-home",type=Path)
    p.add_argument("--desktop-outbox",action="store_true",help="只返回原生定向消息，由当前个人区主对话投递")
    a=p.parse_args()
    if a.desktop_outbox:
        require(a.op=="wake" and a.stop_channel=="hook" and a.review_only and a.thread and
                session("codex") and a.codex_home and os.environ.get("CODEX_HOME") and
                a.codex_home.resolve(strict=True)==Path(os.environ["CODEX_HOME"]).resolve(strict=True),
                "需指定本区、当前主对话与专用目标，且仅允许单钩子核校")
    if a.op=="demo":
        return demo()
    require(a.home,"需要专用副本")
    home=safe_home(a.home)
    if a.op=="list":
        rows=[]
        for file in sorted(home.glob("native05-*.sqlite3")):
            event=file.stem.removeprefix("native05-")
            with closing(Broker(home,event)) as b:
                m=b.meta()
                rows.append({"event":event,"host":m["host"],"phase":m["phase"],
                             "batch":b.seed["base"]["batch"]["id"],"claims":m["claims"],
                             "candidate":m.get("candidate","")[:12]})
        return rows
    if a.op=="prime":
        return {"prompt":primer(home,Path(__file__).resolve(),a.host)}
    if a.op in ("agent","mcp"):
        require(a.host and not a.thread,"访客不能自报会话 ID")
        handler=tools(home,a.host)
        if a.op=="mcp":
            return mcp.serve(handler)
        packet=json.loads(sys.stdin.buffer.read(65537).decode("utf-8-sig"),object_pairs_hook=mcp._unique)
        return mcp.call(handler,packet["name"],packet["arguments"])
    if a.op=="emit":
        require(a.key and a.host and a.thread,"需要唯一业务键和指定原生会话")
        require(a.trigger!="result","前序结果只能通过 verify 触发")
        with Inbox(home/"inbox05.sqlite3") as box:
            event=box.put(a.key,a.trigger,{"host":a.host,"thread":a.thread,"instruction":a.text},due=a.due)
            create(home,a.host,a.thread,instruction=a.text,event=event)
    else:
        event=a.event
    if a.op=="watch":
        return watch(home,event,a.watch_seconds or 300)
    if a.op=="wait":
        require(event,"需要已登记事件")
        with Inbox(home/"inbox05.sqlite3") as box,closing(Broker(home,event)) as b:
            ticket=notification_key(box,b)
            remaining=box.get(ticket)["due"]-time.time()
        if remaining>0:
            time.sleep(remaining)
    if a.op in ("wake","wait") or (a.op=="emit" and a.send):
        require(event,"需指定事件")
        require(not (a.stop_channel=="hook" and a.watch_seconds),"单独钩子模式禁止启动观察器")
        if a.watch_seconds or a.probe_seconds or a.stop_channel or a.review_only:
            with closing(Broker(home,event)) as b:
                m=b.meta()
                if a.desktop_outbox:
                    require(m["host"]=="codex" and a.thread==m["thread"],"定向消息目标不符")
                eligible=m["phase"]=="ready" and m["notify"]=="pending" and not b.blocked()
            if eligible:
                arm(home,event,probe_seconds=a.probe_seconds,codex_home=a.codex_home,
                    channel=a.stop_channel,review_only=a.review_only,
                    desktop_source=session("codex") if a.desktop_outbox else None)
        result=issue(home,event,desktop_target=a.thread if a.desktop_outbox else None)
        if a.desktop_outbox and isinstance(result["delivery"],dict) and result["delivery"].get("status")=="desktop_pending":
            result["message"]=notice(event)
        if a.watch_seconds and isinstance(result["delivery"],dict):
            result["watch"]=watch(home,event,a.watch_seconds)
        return result
    with closing(Broker(home,event)) as b:
        if a.op=="hook-spec":
            from pull05.hook import specification
            return specification(home,b.meta())
        if a.op in ("pause","correct","resume"):
            return b.control(a.op,text=a.text,host=a.host,thread=a.thread)
        if a.op=="verify":
            result=b.verify(a.thread,a.turn or "")
            with Inbox(home/"inbox05.sqlite3") as box:
                ticket=notification_key(box,b)
                entry=box.get(ticket)
                if entry and entry["state"]=="uncertain":
                    box.reconcile(ticket,entry["attempt"],"delivered",a.turn)
            if a.then_host:
                require(a.then_thread and a.text and a.send,"后续任务需绑定目标、说明及 --send")
                result["follow"]=follow(home,b,a.then_host,a.then_thread,a.text)
            return result
        if a.op=="decide":
            return b.decide(a.token,a.choice)
        out=b.status()
        if a.op in ("report","audit"):
            m=b.meta()
            out.update(audit=b.audit(),stop_evidence=b.stop_evidence(),flow=b.rt.state()["flow"],thread=m["thread"],
                       candidate=m.get("candidate"),ack=m.get("ack"),turn=m.get("turn"))
            if m.get("answer"):
                out["answer"]=m["answer"]
            if m["phase"]=="review" and a.op=="report":
                out["review_token"]=b.rt.state()["entry"]
        return out


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        value=main()
        if value is not None:
            print(json.dumps(value,ensure_ascii=False,indent=2))
    except (KeyError,TypeError,OSError,RuntimeError,sqlite3.Error,ValueError) as error:
        print("未执行 · "+str(error),file=sys.stderr)
        raise SystemExit(2)
