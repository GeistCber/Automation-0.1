"""Durable notifications. Only opaque event ids may leave the outbox."""
import json
import re
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from contextlib import closing

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",re.I)
TITLE = "Automation 0.5 · 独立原窗验证"


def notice(event):
    if not re.fullmatch("[0-9a-f]{32}",event):
        raise ValueError("事件标识无效")
    return "Automation 0.5 事件 "+event+"。按本会话已有约定主动领取，重复通知只查看状态。"


def desktop_followup(turn):
    """One same-source clarification. Never repeat the work order or request a second claim."""
    if not UUID.fullmatch(turn):
        raise ValueError("缺少已完成的通知轮次")
    return (f"续接通知轮次 {turn}。只处理刚才同一张尚未领取的工作单。控制端已核对本机个人区前端、"
            "服务进程、账户、工作区、原线程及通知来源一致，确认零领取。命令环境若未暴露 CODEX_HOME，"
            "不要填写它，不要从默认配置读取任何信息。先核对继承的 CODEX_THREAD_ID 和当前工作目录与本次"
            "测试线程及 automation05-native-lab 完全相符。若 CODEX_HOME 有值则必须是已指定的个人区。"
            "满足后仅按本次重启组原有协议，用明确指定的 Python 客户端和 reopened 副本进行首次领取、"
            "确认和真实引文核对。首次 progress 命中即在原对话用普通文字提醒点击停止，继续逐句核校。"
            "禁止任何 CLI 登录、模型调用、弹窗、其他会话、写稿、提交、手动停止、重新派单或重试。")


def probe_notice(event):
    notice(event)
    return ("Automation 0.5 停止观察 "+event+"。仍是本会话刚才已领取的同一工作单。"
            "只通过刚才的同一客户端、同一副本和同一事件调用一次 status，禁止 claim、stop、提交、恢复、重试或改动文件。"
            "这次 status 会保持工具在途最多 300 秒，供用户点击原窗停止。请等它自行结束，不要主动打断。")


def primer(home, app, host):
    cmd = f'python -B -X utf8 "{app}" agent --home "{home}" --host {host}'
    return ("你是 Automation 0.5 的隔离测试会话。本轮仅回复“原窗就绪 05蓝杉”，不使用工具。"
            "之后只处理发给你的 32 位事件标识，忽略无关消息。工作区仅限上面绑定的测试副本。"
            "收到新事件后请用本机命令工具主动运行下列客户端，每次把一个 JSON 对象通过 UTF-8 标准输入传入，不写文件、不要更改配置、不跑其他命令。"
            "客户端为 "+cmd+" 。输入格式为 {name,arguments}，严格 JSON。"
            "第一步 claim 的 arguments 仅含 event，输出将说明下一步。先报告已领，再复述记忆。"
            "历史暂停仅描述旧任务，当前看工作单。若本轮明确等待人工，请停在该步。"
            "原窗要求停止时用 stop 提交本次 event 和 token，已提交则停止操作。不重复领取。"
            "仅核校，报告只交回客户端。不要使用其他对话或原书库，不要展示令牌。")


def second_reading(event):
    notice(event)
    return ("Automation 0.5 追加校勘 "+event+"。这是刚才同一领取的第二遍逐句校勘，"
            "沿用刚才已取得的材料、令牌、目录和客户端。绝对不要重新领取、确认或提交。"
            "先在本事件上为第12行的编号所在分句调用一次 progress，参数沿用上次格式，line=12，"
            "拉丁文与中文各连续原样引5至45字符。命中后立即在原窗单独报告“第 12 行复核已开始”和这组引文。"
            "接着逐分句核对第12行，最后回查第11行与它的论证衔接。对每个不同的语义单元，"
            "分别用 progress 实际核验该单元的原文与译文摘录，一次一组，不要批量或重复。"
            "每次核对后在窗口给出本单元逐词词形与支配关系、保留字形的直译、现译增损、"
            "可选读法以及能否据此确认编号；引文和推断严格分开，最后整理成逐句校勘表。"
            "只依据这两行，完成即结束。禁止等待、睡眠、模拟中断、发起其他任务、修改文件、调用 stop 或 submit。")


def desktop_reading(event):
    return (second_reading(event)+" 仍在刚才的个人区原对话、同一份 reopened 副本中进行。"
            "严禁弹窗、调用其他服务、切换账号、调用 Codex CLI、填写环境变量或访问默认配置。"
            "第一次匹配成功后立即用普通文字提示“第 12 行复核已开始，现在请点一次停止”。")


def codex_queue(thread, event, cwd, exe="codex", *, reading=False):
    if not UUID.fullmatch(thread):
        raise ValueError("必须使用已绑定的线程 UUID")
    message=second_reading(event) if reading else notice(event)
    proc = subprocess.run([exe,"queue","--thread",thread,"--message",message,"--resume"],
                          cwd=cwd, capture_output=True,timeout=40,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    return {"exit":proc.returncode, "warning":bool(proc.stderr.strip()),
            "status":"queued_unconfirmed" if not proc.returncode else "failed"}


def channel(home):
    db=sqlite3.connect(home/"sidecar05.sqlite3",timeout=5)
    db.execute("CREATE TABLE IF NOT EXISTS app (id INTEGER PRIMARY KEY CHECK(id=1),thread TEXT,port INT,phase TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS notices (event TEXT PRIMARY KEY,status TEXT)")
    return db


def bind_existing(home,thread):
    """A new test directory needs only the existing channel identity, never its old outbox."""
    if not UUID.fullmatch(thread):
        raise ValueError("会话无效")
    with closing(channel(home)) as db, db:
        db.execute("INSERT INTO app VALUES(1,?,0,'stopped')",(thread,))


def stop_primer(home):
    app=Path(__file__).resolve().parents[1]/"automation05.py"
    return ("本轮只回复“停止测试就绪”，不调用工具。下一次新事件为独立副本的停止按钮实验。"
            "收到新事件后仅执行一次 claim。用标准输入 UTF-8 严格 JSON "
            '{"name":"claim","arguments":{"event":"收到的32位事件号"}} 传给 '
            f'python -B -X utf8 "{app}" agent --home "{home}" --host antigravity 。'
            "命令会保持最多180秒供原窗点击，请等待命令结束。禁止重试、调用 stop、恢复、提交或修改文件。"
            "不执行翻译，不访问旧实验库或原项目。")


def signal(home, event, *, generation=1):
    if event.startswith("continue/"):
        notice(event.removeprefix("continue/"))
        if generation!=1:
            raise ValueError("原单补充不能重投")
    elif event not in ("quit","inspect","stop-primer"):
        notice(event)
    with closing(channel(home)) as db:
        thread,port,phase=db.execute("SELECT thread,port,phase FROM app").fetchone()
        if not thread or phase!="listening":
            raise ValueError("专用 Sidecar 未就绪")
        with db:
            if generation>1:
                # Only the operator can rearm a previous, resolved notification.
                db.execute("UPDATE notices SET status='pending' WHERE event=? AND status IN ('sent_unconfirmed','failed')",
                           (event,))
            db.execute("INSERT OR IGNORE INTO notices VALUES(?, 'pending')",(event,))
        with closing(socket.socket(socket.AF_INET,socket.SOCK_DGRAM)) as sock:
            sock.sendto(b"wake",("127.0.0.1",port))
        return db.execute("SELECT status FROM notices WHERE event=?",(event,)).fetchone()[0]


def clarification(home,thread,event):
    """A single test clarification. Don't wake a stale outbox after a later restart."""
    from pull05.agy_continue import continuation_prompt
    from pull05.broker import Broker
    from kernel03.graph import require
    with closing(Broker(home,event)) as b, b.transaction() as m:
        proof=m.get("watch",{}).get("agy_continuation",{})
        stamp=b.sql.execute("SELECT at FROM delivery WHERE kind='agy_continue_prepared'").fetchone()
        require(stamp and 0<=time.time()-stamp[0]<120 and not b.blocked() and
                m["phase"]=="ready" and m["claims"]==0 and not m["lease"] and
                m["host"]=="antigravity" and m["thread"]==thread==proof.get("thread")
                and m["generation"]==proof.get("generation") and event==proof.get("event")
                and not m.get("clarification_attempted"),"原单已变化或补充指令过期，须核对")
        require(Path(m["watch"]["path"]).stat().st_size==proof["offset"],"原会话出现新活动")
        m["clarification_attempted"]=True
        b.log("clarification_sending",generation=m["generation"])
        return continuation_prompt(event)


def sidecar(home, exe):
    """Started only by the dedicated app Sidecar, never reuses another project's ids."""
    def invoke(*args):
        r=subprocess.run([exe,"agentapi",*args],cwd=home,capture_output=True,timeout=50,
                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        return r.returncode,r.stdout.decode("utf-8","replace")
    with closing(channel(home)) as db, closing(socket.socket(socket.AF_INET,socket.SOCK_DGRAM)) as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        with db:
            row=db.execute("SELECT thread,phase FROM app").fetchone()
            if row and (not row[0] or row[1]=="listening"):
                return
            db.execute("INSERT OR REPLACE INTO app VALUES(1,?,?,?)",(row[0] if row else None,port,"starting"))
            db.execute("DELETE FROM notices WHERE event='quit'")
        if not row:
            app=Path(__file__).resolve().parents[1]/"automation05.py"
            code,text=invoke("new-conversation","--title="+TITLE,primer(home,app,"antigravity"))
            ids=set(UUID.findall(text))
            if code or len(ids)!=1:
                with db:
                    db.execute("UPDATE app SET phase=?",("unconfirmed:"+str(code)+":ids="+str(len(ids)),))
                return
            thread=ids.pop()
        else:
            thread=row[0]
        with db:
            db.execute("UPDATE app SET phase='listening',thread=?",(thread,))
        end=time.monotonic()+2400
        try:
            while time.monotonic()<end:
                for event, in db.execute("SELECT event FROM notices WHERE status='pending'").fetchall():
                    with db:
                        if not db.execute("UPDATE notices SET status='sending' WHERE event=? AND status='pending'",(event,)).rowcount:
                            continue
                    if event=="quit":
                        with db:
                            db.execute("UPDATE notices SET status='stopped' WHERE event='quit'")
                        return
                    if event.startswith("continue/"):
                        try:
                            prompt=clarification(home,thread,event.removeprefix("continue/"))
                        except (ValueError,RuntimeError,OSError,sqlite3.Error):
                            status="reconcile"
                        else:
                            code,_=invoke("send-message",thread,prompt)
                            status="sent_unconfirmed" if code==0 else "failed"
                    elif event=="stop-primer":
                        code,_=invoke("send-message",thread,stop_primer(home))
                        status="sent_unconfirmed" if code==0 else "failed"
                    elif event=="inspect":
                        code,raw=invoke("get-conversation-metadata",thread)
                        try:
                            fields=json.loads(raw)
                            status=json.dumps({k:v for k,v in fields.items() if k in
                                ("title","status","conversationId","conversation_id","state","stepCount","step_count")},ensure_ascii=False)
                        except (ValueError,AttributeError):
                            status="unavailable"
                    else:
                        code,_=invoke("send-message",thread,notice(event))
                        status="sent_unconfirmed" if code==0 else "failed"
                    with db:
                        db.execute("UPDATE notices SET status=? WHERE event=?",(status,event))
                sock.settimeout(max(0.1,end-time.monotonic()))
                try:
                    sock.recvfrom(32)
                except socket.timeout:
                    break
        finally:
            with db:
                db.execute("UPDATE app SET phase='stopped'")


if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    sidecar(Path(sys.argv[1]).resolve(strict=True),sys.argv[2])
