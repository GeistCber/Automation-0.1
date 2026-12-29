"""One operator-authorized clarification for an unclaimed Antigravity stop probe."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys

from kernel03.graph import require
from pull05.broker import Broker
from pull05.delivery import notice


INSTRUCTION = (
    "从第 11 行原样连续摘录 latin、chinese 各 5–45 字符，保留 OCR 拼写和标点。"
    "同一客户端调用一次 progress，arguments 为 event、token、整数 line=11、latin、chinese。"
    "随后在窗口逐句仔细核校第 11、12 行词义、句法和编号，保留编号疑点。"
    "不提交、不调用 stop、不睡眠、不轮询、不写文件、不重试。")


def continuation_prompt(event):
    notice(event)  # Validate the id. Never dispatch the original notification again.
    return (
        "Automation 0.5 原单补充说明 " + event + "。上次额度不足，原单尚未领取。"
        "本次用同一专用副本的停止测试客户端，取代上次只领取并等待 180 秒的演示。"
        "用此前停止测试约定的 UTF-8 标准输入 JSON 客户端先调用一次 claim，"
        "根据返回的 view 复述记忆并调用一次 confirm。不要展示令牌。"
        "确认成功后在本窗口报告已开始核校，再依照 instruction 逐项执行。"
        "工作单中的提交提示不适用，本次禁用 submit。失败直接结束。" + INSTRUCTION)


def _segment(path,offset):
    with path.open("rb") as f:
        require(type(offset) is int and 0<=offset<=f.seek(0,2),"对话记录已截断")
        if offset:
            f.seek(offset-1)
            require(f.read(1)==b"\n","对话游标无效")
        return f.read()


def _message(raw,prompt,*,original=False):
    """Match one system delivery and reject any other user or Sidecar turn."""
    require(raw.endswith(b"\n"),"对话记录不完整")
    expected=" sender=system priority=MESSAGE_PRIORITY_HIGH content="+prompt+"\n</SYSTEM_MESSAGE>"
    match=None
    for line in raw.splitlines():
        step=json.loads(line)
        require(type(step) is dict and step.get("type") and step["type"]!="USER_INPUT",
                "存在其他用户轮次或无效记录")
        kind=step["type"]
        if kind=="SYSTEM_MESSAGE":
            body=step.get("content","")
            require(isinstance(body,str),"系统消息格式无效")
            if "[Message]" not in body:
                continue
            idx=step.get("step_index")
            require(match is None and type(idx) is int and idx>=0 and body.count("[Message]")==1
                    and "\n[Message] " in body and body.rstrip().endswith(expected),"通知不匹配或重复")
            match=idx
        elif original:
            raise ValueError("原通知后已有其他工作，需先对账")
    require(match is not None,"未找到指定通知")
    return match


def _path(w):
    path=Path(w["path"])
    require(path.resolve(strict=True)==path and path.stat().st_nlink==1 and
            path.parts[-4:]==(w["thread"],".system_generated","logs","transcript.jsonl"),
            "原窗记录路径不匹配")
    return path


def prepare(home,event,thread,generation):
    """Trusted operator entry after quota confirmation. Never emit, resume or claim."""
    prompt=continuation_prompt(event)
    with closing(Broker(home,event)) as b, b.transaction() as m:
        w=m.get("watch",{})
        target=("antigravity",thread,generation)
        require(type(generation) is int and (m["host"],m["thread"],m["generation"])==target
                and (w.get("host"),w.get("thread"),w.get("generation"))==target,
                "会话或代次不符")
        require(m["phase"]=="ready" and m["claims"]==0 and m["lease"] is None
                and m["notify"] in ("sidecar_queued","sending","sent_unconfirmed","delivered")
                and not b.blocked() and not any(k in m for k in ("stop","ack","answer","candidate")),
                "仅允许已投递、尚未领取且未停止的原单")
        require(w.get("probe_seconds")==180 and "agy_continuation" not in w and
                not b.sql.execute("SELECT 1 FROM delivery WHERE kind='agy_continue_prepared'").fetchone(),
                "缺少原停止演示或已经准备过补充指令")
        state=b.rt.state()
        require(state["mode"]=="running" and state["stage"]=="model" and
                state["pending"]["status"]=="ready" and state["rev"]==m["revision"]
                and b.seed["base"]["batch"]["id"]=="resp-4/D054/L11-12","原工作单已变化")
        b.check_material()
        raw=_segment(_path(w),w["offset"])
        step=_message(raw,notice(event),original=True)
        proof={"event":event,"generation":generation,"thread":thread,
               "original_step":step,"offset":w["offset"]+len(raw),
               "original_sha256":hashlib.sha256(raw).hexdigest(),
               "prompt_sha256":hashlib.sha256(prompt.encode()).hexdigest(),
               "original_instruction":m["instruction"],"probe_seconds":w["probe_seconds"]}
        w.update(agy_continuation=proof,probe_seconds=0)
        m["instruction"]=INSTRUCTION
        b.log("agy_continue_prepared",**proof)
    return {"prompt":prompt,"event":event,"generation":generation}


def continuation_turn(path,w,event):
    """Return only an observed clarification step. Ambiguity requires reconciliation."""
    try:
        c=w["agy_continuation"]
        if (w["host"]!="antigravity" or w["probe_seconds"]!=0 or Path(path)!=_path(w)
                or (c["event"],c["generation"],c["thread"])!=(event,w["generation"],w["thread"])):
            return None
        prompt=continuation_prompt(event)
        raw=_segment(Path(path),w["offset"])
        cut=c["offset"]-w["offset"]
        if not (0<cut<len(raw) and hashlib.sha256(raw[:cut]).hexdigest()==c["original_sha256"]
                and hashlib.sha256(prompt.encode()).hexdigest()==c["prompt_sha256"]
                and _message(raw[:cut],notice(event),original=True)==c["original_step"]):
            return None
        current=_message(raw[cut:],prompt)
        if current>c["original_step"]:
            return "step-"+str(current)
    except (KeyError,TypeError,ValueError,OSError):
        return None
    return None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("op",choices=["prepare"])
    parser.add_argument("--home",type=Path,required=True)
    parser.add_argument("--event",required=True)
    parser.add_argument("--thread",required=True)
    parser.add_argument("--generation",type=int,required=True)
    parser.add_argument("--send",action="store_true",help="仅向已核实的独立 Sidecar 提交一次补充说明")
    parser.add_argument("--quota-confirmed",action="store_true",required=True,
                        help="操作者已确认当前账号额度恢复，未确认禁止准备")
    args=parser.parse_args(argv)
    if args.send:
        import sqlite3
        from pull05.delivery import signal
        dbfile=(args.home/"sidecar05.sqlite3").resolve(strict=True)
        with closing(sqlite3.connect(dbfile.as_uri()+"?mode=ro",uri=True)) as db:
            require(db.execute("SELECT thread,phase FROM app").fetchone()==(args.thread,"listening")
                    and db.execute("SELECT status FROM notices WHERE event=?",(args.event,)).fetchone()==("sent_unconfirmed",)
                    and not db.execute("SELECT 1 FROM notices WHERE event=?",("continue/"+args.event,)).fetchone(),
                    "原投递或测试 Sidecar 绑定不满足补充条件")
        prepare(args.home,args.event,args.thread,args.generation)
        return {"event":args.event,"clarification":signal(args.home,"continue/"+args.event)}
    return prepare(args.home,args.event,args.thread,args.generation)


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(),ensure_ascii=False))
    except (OSError,ValueError,RuntimeError,KeyError,TypeError) as exc:
        sys.exit("未准备补充指令 · "+str(exc))
