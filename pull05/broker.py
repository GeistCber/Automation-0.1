"""Delivery ledger next to a 0.4 runtime. No control over a desktop model loop."""
from contextlib import closing, contextmanager
from pathlib import Path
import json
import secrets
import sqlite3
import time

from actions04.host import Host, ROOT
from jobs.review03 import safe_home
from jobs.review04 import seed_from_copy, check_copy, audit_copy
from jobs.handoff04 import handoff_from_copy, check_ack
from kernel03.graph import digest, encode, require, load
from kernel03.runtime import Runtime, uid
from pull05.delivery import UUID


def policy():
    rules=load(ROOT.parent/"native05.json")
    require(rules["version"]==1 and rules["delivery"]=="pull" and rules["stop_at"]=="human"
            and rules["max_unconfirmed"]==1 and rules["allow_publish"] is False, "不支持的策略")
    return rules


def legacy_issue(home):
    path=home/"prior-04.sqlite3"
    if not path.exists():
        return []
    with closing(Runtime(path,readonly=True)) as old:
        audit_copy(home,old)
        s=old.state()
        require(s["stage"]=="accepted" and s["mode"]=="closed", "前序报告未接受")
        return [{"line":r["line"],"note":r["note"]} for r in s["facts"]["answer"]["rows"]
                if r["verdict"]!="大意相符"]


def dbpath(home,event):
    require(isinstance(event,str) and len(event)==32 and all(c in "0123456789abcdef" for c in event),
            "事件格式错误")
    return safe_home(home)/("native05-"+event+".sqlite3")


def create(home, host, thread, *, instruction="", event=None, predecessor=None):
    home=safe_home(home)
    limits=policy()
    require(host in limits["allowed_hosts"] and UUID.fullmatch(thread),"未授权的宿主或会话")
    require(len(instruction)<=180,"要求过长")
    event=event or uid()
    path=dbpath(home,event)
    if path.exists():
        with closing(Broker(home,event)) as b:
            m=b.meta()
            require((m["host"],m["thread"],m["instruction"])==(host,thread,instruction)
                    and b.seed.get("predecessor")==predecessor,"重复事件内容冲突")
            return event
    seed=seed_from_copy(home)
    require(len(seed["base"]["batch"]["lines"])<=limits["max_rows"],"批量超限")
    seed["fixed"]["handoff"]=handoff_from_copy(home,seed["base"])
    seed["issues"]=legacy_issue(home)
    if predecessor:
        seed["predecessor"]=predecessor
    seed["delivery05"]=limits
    flow=load(ROOT/"review.json")
    with closing(Runtime(path,create=True)) as db:
        db.initialize(Host().bind(seed,flow),flow)
        db.control("resume")
        s=Host().step(db)
        require(s["stage"]=="model" and s["pending"]["status"]=="ready","工作单未就绪")
        require(len(encode(s["facts"]["request"]).encode())<=limits["max_request_bytes"],"材料预算超限")
        db.db.executescript("""
          CREATE TABLE binding(one INTEGER PRIMARY KEY CHECK(one=1),body TEXT NOT NULL);
          CREATE TABLE delivery(seq INTEGER PRIMARY KEY,kind TEXT,at REAL,detail TEXT);
        """)
        meta=dict(event=event,host=host,thread=thread,instruction=instruction,phase="ready",claims=0,
                  notify="pending",revision=s["rev"],generation=1,lease=None)
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            db.db.execute("INSERT INTO binding VALUES(1,?)",(encode(meta),))
            db.db.execute("INSERT INTO delivery(kind,at,detail) VALUES('ready',?,?)",
                          (time.time(),encode({"instance":s["instance"],"flow":s["flow"]})))
    return event


class Broker:
    def __init__(self,home,event):
        self.home=safe_home(home)
        self.rt=Runtime(dbpath(self.home,event))
        self.sql=self.rt.db
        self.seed=self.rt.inputs(self.rt.state())
        self.rules=self.seed["delivery05"]
        require(self.meta()["event"]==event,"错库")
        # A retry key, thread or provider is not a new business assignment.
        base=self.seed["base"]
        self.scope=digest([base.get("legacy",{}).get("state",{}).get("instance_id"),
                           base["batch"]["id"],self.rt.state()["flow"]])
        guard=self.home/"stops05.sqlite3"
        require(guard.resolve()==guard and (not guard.exists() or guard.stat().st_nlink==1),"停止库不是独立文件")
        self.sql.execute("ATTACH DATABASE ? AS stops",(str(guard),))
        self.sql.execute("CREATE TABLE IF NOT EXISTS stops.holds(scope TEXT,event TEXT PRIMARY KEY,reason TEXT)")

    def close(self):
        self.rt.close()

    def meta(self):
        return json.loads(self.sql.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])

    def log(self,kind,**details):
        self.sql.execute("INSERT INTO delivery(kind,at,detail) VALUES(?,?,?)",(kind,time.time(),encode(details)))

    def blocked(self):
        return bool(self.sql.execute("SELECT 1 FROM stops.holds WHERE scope=?",(self.scope,)).fetchone())

    def _hold(self,m,reason,proof=None):
        """Revoke the externally visible capability and freeze the runtime atomically."""
        require(m["phase"] in ("ready","claiming","claimed","confirmed","submitted"),"不可停止当前阶段")
        s=self.rt.state()
        require(s["mode"]=="running" and s["stage"]=="model","不是可撤销的模型动作")
        descriptor={"stage":s["stage"],"reason":reason,"rev":s["rev"]+1,
                    "generation":m["generation"],"proof":proof or {}}
        m.update(held=m["phase"],phase="paused",lease=None,stop=descriptor,
                 pending_before=s["pending"]["status"])
        s["pending"]["status"]="held"
        s.update(mode="paused",reason=reason,last_stop=descriptor)
        self.rt._append(s,"pause",descriptor)
        m["revision"]=s["rev"]
        self.sql.execute("INSERT INTO stops.holds VALUES(?,?,?)",(self.scope,m["event"],reason))
        self.log("revoked",reason=reason,generation=m["generation"])

    def native_stop(self,thread,generation,proof):
        with self.transaction() as m:
            require(thread==m["thread"] and generation==m["generation"],"过期会话或代次")
            w=m.get("watch",{})
            require((w.get("host"),w.get("thread"),w.get("generation"))==
                    (m["host"],thread,generation),"停止观察未绑定本次领取")
            valid={"codex":{("codex.turn_aborted","interrupted"),("codex.Interrupt","interrupted")},
                   "antigravity":{("antigravity.Stop","USER_CANCELED")}}
            require((proof.get("source"),proof.get("reason")) in valid[m["host"]]
                    and isinstance(proof.get("turn"),str) and proof["turn"].strip(),"没有明确中断信号")
            if w.get("channel")=="hook":
                require(proof["source"]=="codex.Interrupt","仅允许原生 Interrupt 回调")
            if w.get("channel"):
                require(w.get("turn")==proof["turn"],"信号与领取轮次不符")
            if m["phase"]=="paused":
                prev=m.get("stop",{})
                if (prev.get("generation")==generation and prev.get("reason")=="native_interrupt"
                        and prev["proof"]["turn"]==proof["turn"] and proof["source"]!=prev["proof"]["source"]):
                    # One diagnostic receipt per source, never another runtime transition.
                    seen=any(json.loads(r[0])["generation"]==generation for r in
                             self.sql.execute("SELECT detail FROM delivery WHERE kind='stop_duplicate'"))
                    if not seen:
                        self.log("stop_duplicate",generation=generation,**proof)
                return False
            require(m["notify"]!="pending" or m["phase"]!="ready","尚未投递")
            self._hold(m,"native_interrupt",proof)
            self.log("native_stop",generation=generation,**proof)
            return True

    @contextmanager
    def transaction(self):
        with self.sql:
            self.sql.execute("BEGIN IMMEDIATE")
            m=self.meta()
            yield m
            self.sql.execute("UPDATE binding SET body=? WHERE one=1",(encode(m),))

    def status(self):
        m=self.meta()
        s=self.rt.state()
        return {**{k:m[k] for k in ("event","phase","notify","host","claims","generation","instruction")},
                "runtime_mode":s["mode"],"lease_active":bool(m["lease"]) and not self.blocked()
                and m["phase"] in ("claiming","claimed","confirmed"),
                "blocked":self.blocked(),"stop":m.get("stop"),
                "stage":s["stage"],"revision":s["rev"],"batch":self.seed["base"]["batch"]["id"],
                "events":[r[0] for r in self.sql.execute("SELECT kind FROM delivery ORDER BY seq")]}

    def notify(self,send):
        with self.transaction() as m:
            if self.blocked() or m["phase"]!="ready" or m["notify"]!="pending":
                return {"status":"suppressed"}
            m["notify"]="unknown"
            self.log("notifying",host=m["host"],generation=m["generation"])
        result=send(m["host"],m["thread"],m["event"])
        with self.transaction() as after:
            if m["generation"]==after["generation"]:
                after["notify"]=result["status"]
                self.log("notification",**result)
        return result

    def control(self,op,*,text="",host=None,thread=None):
        with self.transaction() as m:
            if op=="pause":
                require(m["phase"] in ("ready","claiming","claimed","confirmed","submitted"),"当前不可暂停")
                if thread:
                    require(m["thread"]==thread and text.strip(),"停止证据与原窗不符")
                    self.log("window_stop_observed",thread=thread,observation=text[:120])
                self._hold(m,"manual_hold")
            elif op=="resume":
                require(m["phase"]=="paused","仅明确暂停后可恢复")
                if m.get("stop",{}).get("reason")=="reconcile_cancel":
                    require(text.strip(),"需核对无法唯一关联的取消信号，再说明恢复依据")
                if m.get("stop"):
                    s=self.rt.state()
                    require(s["mode"]=="paused" and s["pending"]["status"]=="held"
                            and s["last_stop"]==m["stop"],"暂停凭据不匹配")
                    s["pending"]["status"]=m.pop("pending_before")
                    s.update(mode="running",reason="enabled")
                    self.rt._append(s,"resume",{"generation":m["generation"],"reason":"operator"})
                    m["revision"]=s["rev"]
                    self.sql.execute("DELETE FROM stops.holds WHERE scope=? AND event=?",(self.scope,m["event"]))
                if m["held"]=="submitted":
                    require(not host and not thread,"已有结果，只可验收")
                    m["phase"]="submitted"
                else:
                    if m["held"]=="claiming":
                        require(text.strip(),"在途状态未知，须先对账并说明恢复依据")
                        state=self.rt.state()
                        require(state["stage"]=="model" and state["pending"]["status"] in ("ready","issued"),
                                "先对账，不得重发")
                        m["revision"]=state["rev"]
                    if host or thread:
                        require(host in self.rules["allowed_hosts"] and UUID.fullmatch(thread or ""),"重绑无效")
                        m.update(host=host,thread=thread)
                    m.update(phase="ready",generation=m["generation"]+1,notify="pending")
                    m.pop("ack",None)
                    m.pop("watch",None)
                    m.pop("status_probe",None)
                    if text:
                        require(len(text)<=180,"恢复指令过长")
                        m["instruction"]=text
            elif op=="correct":
                require(m["phase"] in ("claimed","confirmed") and 0<len(text)<=180,"纠正不可用")
                m.update(instruction=text,phase="claimed")
            else:
                raise ValueError("控制命令无效")
            self.log(op,generation=m["generation"],instruction=m["instruction"])
        return self.status()

    def audit(self):
        audit=self.rt.audit()
        m=self.meta()
        s=self.rt.state()
        if m.get("stop") and m["phase"]=="paused":
            require(s["mode"]=="paused" and s["pending"]["status"]=="held" and
                    s["last_stop"]==m["stop"] and m["lease"] is None and
                    self.sql.execute("SELECT 1 FROM stops.holds WHERE scope=? AND event=?",
                                     (self.scope,m["event"])).fetchone(),"停止状态不一致")
        self.check_material()
        if "answer" in m:
            self.validate(m["answer"])
            check_ack(self.seed["fixed"]["handoff"],m["ack"])
            require(digest(m["answer"])==m["candidate"],"本地候选已变化")
        if m["phase"] in ("review","closed"):
            facts=s["facts"]
            proof=facts["proof"]
            require(facts["answer"]==m["answer"] and proof["candidate"]==m["candidate"]
                    and proof["evidence"]==digest(facts["evidence"])
                    and proof["source"]==digest(self.seed["fixed"]["source"])
                    and facts["evidence"]["binding"]=={"adapter":m["host"]+"-native","thread":m["thread"]}
                    and facts["evidence"]["transport"]=={"channel":"pull","event":m["event"],"observation":m["turn"]}
                    and facts["evidence"]["handoff"]==m["ack"],"原窗回执核对失败")
            if s["mode"]=="closed":
                require(facts["actor"]=="operator" and facts["reviewed_hash"]==m["candidate"]
                        and s["stage"]=={"approve":"accepted","reject":"rejected"}[facts["decision"]],
                        "人工回执不符")
        return audit

    def stop_evidence(self):
        """Read the ordered receipts. Auditing never initiates an observer or applies a stop."""
        m=self.meta()
        w=m.get("watch",{})
        signals=[]
        for seq,kind,at,raw in self.sql.execute(
                "SELECT seq,kind,at,detail FROM delivery WHERE kind IN ('native_stop','stop_duplicate') ORDER BY seq"):
            proof=json.loads(raw)
            if proof.get("generation")==m["generation"]:
                signals.append(dict(seq=seq,source=proof["source"],turn=proof["turn"],received=proof.get("received"),
                                    recorded=at,applied=(kind=="native_stop")))
        return dict(channel=w.get("channel"),generation=m["generation"],signals=signals,
                    pending=self.rt.state()["pending"]["status"] if self.rt.state().get("pending") else None)

    def decide(self,token,choice):
        m=self.meta()
        require(m["phase"]=="review" and choice and token,"需要复核令牌和明确决定")
        self.audit()
        if self.rt.state()["mode"]!="closed":
            Host().decide(self.rt,token,choice,"operator")
        with self.transaction() as current:
            s=self.rt.state()
            require(s["mode"]=="closed" and s["facts"]["decision"]==choice
                    and s["facts"]["reviewed_hash"]==current["candidate"],"人工决定冲突")
            if current["phase"]=="review":
                current["phase"]="closed"
                self.log("decision",choice=choice,candidate=current["candidate"])
        return self.status()

    def handle(self,name,args,host,thread):
        require(args["event"]==self.meta()["event"],"错误事件")
        with self.transaction() as m:
            require(host==m["host"] and thread==m["thread"],"非绑定会话")
            if name=="status":
                return self.status()
            fixed=self.seed["fixed"]
            if name=="claim":
                require(not self.blocked(),"该批任务已停止，需明确恢复")
                require(m["phase"]=="ready" and m["claims"]<self.rules["max_claims"],"已领取、已停止或超出预算")
                s=self.rt.state()
                require(s["mode"]=="running" and s["stage"]=="model" and
                        s["rev"]==m["revision"] and s["pending"]["status"] in ("ready","issued"),"版本不符")
                self.check_material()
                w=m.get("watch",{})
                if host=="codex" and w.get("channel") in ("hook","dual"):
                    from pull05.codex_stop import bound_turn
                    turn=bound_turn(Path(w["path"]),thread,m["event"],w["offset"],
                                    desktop_source=w.get("desktop_source"))
                    require(turn and w["generation"]==m["generation"] and w["thread"]==thread,
                            "无法在领取前关联唯一原生通知轮次")
                    w["turn"]=turn
                    if w.get("desktop_source"):
                        require(m["notify"]=="desktop_pending","未登记原生定向消息")
                        m["notify"]="delivered"
                    self.log("turn_bound",generation=m["generation"],turn=turn)
                m.update(phase="claiming",claims=m["claims"]+1,lease=secrets.token_hex(16))
                self.log("claiming",generation=m["generation"],host=host)
            else:
                require(m["lease"] and secrets.compare_digest(m["lease"],args["token"]),"令牌失效")
                if name=="stop":
                    require(m["phase"] in ("claimed","confirmed"),"当前不可撤销")
                    self._hold(m,"window_request")
                    self.log("window_stop_requested",host=host,generation=m["generation"])
                    return {"status":"paused","next":"已撤销本次领取，不得继续提交。"}
                if m["phase"] in ("claimed","confirmed"):
                    require(not self.blocked(),"同一业务已暂停，禁止继续提交")
                if name=="confirm":
                    require(m["phase"] in ("claimed","confirmed"),"不可确认")
                    check_ack(fixed["handoff"],args["ack"])
                    m.update(phase="confirmed",ack=args["ack"])
                    self.log("confirmed",ack=digest(args["ack"]))
                    lab=m.get("watch",{})
                    checking=lab.get("review_only") or lab.get("agy_continuation")
                    return {"current_status":"本次副本已明确恢复。view.mode 和 manual_hold 仅为历史记忆，当前按本次 instruction 和窗口实时指示执行。",
                            "predecessor":self.seed.get("predecessor"),
                            "instruction":m["instruction"],"prior_open_questions":self.seed["issues"],
                            "work":self.rt.state()["facts"]["request"]["prompt"],
                            "next":("实际核校。先用 progress 交第11行一组原文与译文的逐字短引，再在原窗逐项分析两行。不可提交候选。" if checking else
                                    "先在当前窗口简述已识别的进度。遵守 instruction。用 submit 提交 event、token、answer。answer 含 attempt、batch、rows，每行含 line、latin、chinese、verdict、note。")}
                if name=="progress":
                    require(m["phase"]=="confirmed","尚未确认工作单")
                    w=m.get("watch",{})
                    if w.get("continuation")=="review" and not w.get("turn"):
                        from pull05.codex_stop import bound_turn
                        turn=bound_turn(Path(w["path"]),thread,m["event"],w["offset"],continuation="review",
                                        desktop_source=w.get("desktop_source"))
                        require(turn and turn!=w["previous_turn"],"追加校勘未关联到新轮次")
                        w["turn"]=turn
                        self.log("turn_bound",generation=m["generation"],turn=turn)
                        self.log("reading_matched",generation=m["generation"],line=args["line"])
                    rows={r["line"]:r for r in fixed["source"]["rows"]}
                    row=rows.get(args["line"])
                    require(row and all(5<=len(args[f].strip())<=45 and args[f] in row[f]
                                        for f in ("latin","chinese")),"片段须逐字来自当前工作单")
                    detail=dict(generation=m["generation"],line=args["line"],
                                excerpts=digest([args["latin"],args["chinese"]]))
                    if not self.sql.execute("SELECT 1 FROM delivery WHERE kind='review_progress' AND detail=?",
                                            (encode(detail),)).fetchone():
                        self.log("review_progress",**detail)
                    return {"status":"matched","next":"继续逐句核校。进度不作为候选。"}
                require(name=="submit","不支持的操作")
                w=m.get("watch",{})
                require(not (w.get("review_only") or w.get("agy_continuation")),"停止实验禁止提交候选")
                answer=args["answer"]
                if m["phase"] in ("submitted","checking","review","closed"):
                    require(digest(answer)==m["candidate"],"冲突结果")
                    return {"status":"duplicate","candidate":m["candidate"]}
                require(m["phase"]=="confirmed" and len(encode(answer).encode())<=self.rules["max_response_bytes"],"未确认或超出预算")
                self.validate(answer)
                m.update(phase="submitted",candidate=digest(answer),answer=answer)
                self.log("stored",candidate=m["candidate"],host=host)
                return {"status":"stored","candidate":m["candidate"],"next":"候选已收存，停止，等待独立验收。"}
        # The durable lease wins first. If interrupted between stores, fail closed.
        if s["pending"]["status"]=="ready":
            s=self.rt.claim(s["rev"])
        with self.transaction() as current:
            require(current["phase"]=="claiming" and current["lease"]==m["lease"],"领取已取消")
            require(not self.blocked(),"同一业务已暂停，禁止发放令牌")
            current.update(phase="claimed",revision=s["rev"])
            self.log("claimed",revision=s["rev"],host=host)
            return {"event":m["event"],"token":m["lease"],"view":fixed["handoff"]["view"],
                    "current_status":"本次副本已恢复，view 表示历史暂停点。先复述记忆，按本次指令继续。",
                    "next":"根据 view 自主推断，调用 confirm，arguments 为 event、token、ack。ack 必须只含 instance、revision 整数、previous_executor、last_batch、stop_reason、next_batch、last_effect（最后一个 effect_id）。批次用完整 id。若原窗收到停止指令，改用 stop，arguments 仅 event、token。"}

    def check_material(self):
        job=check_copy(self.home,self.seed)
        require(job.seed()==self.seed["base"] and legacy_issue(self.home)==self.seed["issues"],"副本或上次验收已改变")
        return job.job

    def validate(self,answer):
        job=self.check_material()
        source=self.seed["fixed"]["source"]
        job.validate(source["batch"],source["attempt"],answer)

    def verify(self,thread,turn):
        """Operator must have independently observed this response on the original thread."""
        with self.transaction() as m:
            require(m["thread"]==thread and turn.strip() and len(turn)<=100,"缺少原窗证据")
            if m["phase"] in ("review","closed"):
                require(m["turn"]==turn,"验收轮次冲突")
                return self.status()
            require(m["phase"] in ("submitted","checking"),"尚无可验候选")
            require(not self.blocked(),"同一业务已暂停，保留候选")
            self.validate(m["answer"])
            check_ack(self.seed["fixed"]["handoff"],m["ack"])
            require(m["candidate"]==digest(m["answer"]),"候选变化")
            if m["phase"]=="submitted":
                m.update(phase="checking",turn=turn)
                self.log("window_checked",thread=thread,turn=turn)
            require(m["turn"]==turn,"核对记录冲突")
        evidence={"binding":{"adapter":m["host"]+"-native","thread":thread},
                  "transport":{"observation":turn,"channel":"pull","event":m["event"]},
                  "handoff":m["ack"],"instruction":m["instruction"],"generation":m["generation"]}
        s=self.rt.state()
        if s["stage"]=="model":
            self.rt.observe(s["entry"],{"answer":m["answer"],"evidence":evidence})
            s=self.rt.advance(s["entry"])
        if s["stage"]=="verify":
            proof={"candidate":m["candidate"],"source":digest(self.seed["fixed"]["source"]),
                   "evidence":digest(evidence),"lines":self.seed["base"]["batch"]["lines"],
                   "matched_quotes":2*len(m["answer"]["rows"])}
            require(s["facts"]["evidence"]==evidence and s["facts"]["answer"]==m["answer"],"执行证据不符")
            s=self.rt.step(lambda *_:{"proof":proof})
        require(s["stage"]=="human" and s["facts"]["proof"]["candidate"]==m["candidate"],"验收未完成")
        with self.transaction() as m:
            if m["phase"]=="checking":
                m["phase"]="review"
                m["notify"]="delivered"
                self.log("verified",candidate=m["candidate"])
        return self.status()
