"""Two bounded AT VII batches. Source material and historical ledgers are read-only."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from actions04.host import ROOT, describe
from config import TRANSLATION_DIR
from jobs.review03 import archive
from jobs.translation import Translation
from kernel03.graph import digest, encode, load, require, validate
from kernel03.runtime import Runtime, uid


SCOPES = ((84, 85), (86, 87))
LINES = {84: [6], 85: [7], 86: [8, 9, 10, 11], 87: [12]}
SPANS = {
    84: ((277, 6, 6),),
    85: ((277, 8, 12),),
    86: ((277, 14, 32),),
    87: ((277, 34, 34), (278, 3, 12)),
}
APPARATUS = {84: (277, (40,)), 86: (277, (36, 37, 38, 42)), 87: (278, (32, 34, 36, 38))}
TERMS = {
    "meditatio",
    "objectiones / responsiones",
    "ratio (rationes)",
    "fides / gratia",
    "perceptio / percipere",
    "clare & distincte",
    "assensio (assensionem cohibere)",
    "voluntas / affectus / judicium",
    "usus vitae / contemplatio veritatis",
}
PAGE = '<m pdf="278" print="248"/>'
CHECKPOINT = TRANSLATION_DIR / "checkpoint.json"


def _batch(i):
    paragraphs = list(SCOPES[i])
    return {
        "id": f"resp-4/D054/P{paragraphs[0]}-{paragraphs[-1]}",
        "paragraphs": paragraphs,
        "lines": [line for n in paragraphs for line in LINES[n]],
    }


def _lines(root, snapshot, key):
    """Fingerprint the exact historic bytes while only parsing the lines we need."""
    file = root / snapshot["refs"][key]
    require(
        file.is_relative_to(root)
        and file.resolve(strict=True) == file
        and file.is_file()
        and file.stat().st_nlink == 1,
        "材料须为副本内的独立文件",
    )
    sha = hashlib.sha256()
    with file.open("rb") as stream:
        for number, raw in enumerate(stream, 1):
            sha.update(raw)
            yield number, raw.decode("utf-8-sig" if number == 1 else "utf-8").strip()
    require(sha.hexdigest() == snapshot["file_sha256"][key], key + " 与冻结记录不符")


def _book(lines, snapshot):
    section = in_paragraphs = False
    count = 0
    fields = {"glossary": {}, "cursor": {}}
    group = last = None
    for _, line in lines:
        if line.startswith('"source":'):
            require(
                json.loads(line.split(":", 1)[1].rstrip(",")) == snapshot["refs"]["source"],
                "书稿来源不符",
            )
        if line == '"id": "resp-4",':
            section = True
        elif section and line == '"paragraphs": [':
            in_paragraphs = True
        elif in_paragraphs:
            if line.startswith("]"):
                section = in_paragraphs = False
            else:
                count += 1
                if count == 83:
                    last = json.loads(line.rstrip(","))
        elif line in ('"glossary": {', '"cursor": {'):
            group = line.split('"')[1]
        elif group and line.startswith("}"):
            group = None
        elif group:
            entry = json.loads("{" + line.rstrip(",") + "}")
            if group == "cursor" or TERMS.intersection(entry):
                fields[group].update(entry)
    formal = snapshot["domain"]["formal"]
    cursor = fields["cursor"]
    require(
        count == 83
        and last
        and cursor.get("section") == "resp-4"
        and digest(cursor) == formal["cursor_sha256"]
        and cursor["next"].startswith(formal["next_heading"])
        and set(fields["glossary"]) == TERMS,
        "书稿 §83 断点或术语表变化",
    )
    return {**fields, "paragraph83": last}


def _pages(lines):
    pages = {}
    page = None
    for _, line in lines:
        if line.startswith('"pdf":'):
            page = int(line.split(":")[1].rstrip(","))
        elif page in (277, 278) and line.startswith('"wikitext":'):
            text = json.loads(line.split(":", 1)[1].rstrip(","))
            pages[page] = dict(enumerate(text.splitlines(), 1))
    require(
        set(pages) == {277, 278} and "Supereft facramentum" in pages[278].get(14, ""),
        "§88 界标缺失",
    )
    rows = {}
    for paragraph, spans in SPANS.items():
        raw = " ".join(pages[p][n] for p, start, end in spans for n in range(start, end + 1))
        rows[paragraph] = dict(
            paragraph=paragraph,
            pdf_lines=[list(span) for span in spans],
            latin=" ".join(raw.split()),
            lines=LINES[paragraph][:],
        )
        if paragraph in APPARATUS:
            pdf, numbers = APPARATUS[paragraph]
            require(all(pages[pdf].get(n, "").strip() for n in numbers), "页底校记位置变化")
            rows[paragraph]["apparatus"] = [
                dict(pdf=pdf, line=n, ocr=pages[pdf][n].strip()) for n in numbers
            ]
    return rows


def _pairs(rows, auxiliary):
    # D054 subdivides §86 into four lines. Do not merge OCR words across hyphenation.
    body = rows[86]["latin"]
    cuts = [
        body.index(s)
        for s in ("Itaque, quôd ea", "Et hsec unica", "Neque dici débet", "Et quamvis ignis")
    ] + [len(body)]
    require(
        cuts[0] == 0 and cuts == sorted(cuts) and set(auxiliary) == set(range(6, 13)),
        "辅助行边界变化",
    )
    latin = {6: rows[84]["latin"], 7: rows[85]["latin"], 12: rows[87]["latin"]}
    latin.update({i + 8: body[a:b].strip() for i, (a, b) in enumerate(zip(cuts, cuts[1:]))})
    return {i: dict(line=i, latin=latin[i], chinese=auxiliary[i]) for i in range(6, 13)}


def _history(home, pairs):
    # ReviewCopy.plan() reads an entire book. Only the two archived ledgers are needed here.
    old = archive(home / "checkpoint-02.sqlite3")
    previous = old["state"]
    receipts = old["receipts"]
    require(
        previous["mode"] == "paused"
        and previous["reason"] == "manual_hold"
        and previous["revision"] == 26
        and previous["done"] == len(receipts) == 2
        and previous["plan"]["adapter"] == "codex-app-server"
        and receipts[-1]["batch_id"] == "resp-4/D054/L9-10",
        "0.2 引文核校断点不符",
    )
    with closing(Runtime(home / "prior-04.sqlite3", readonly=True)) as rt:
        trace = rt.audit()
        state = rt.state()
        seed = rt.inputs(state)
        facts = state["facts"]
        answer = facts["answer"]
        require(
            seed["base"]["legacy"] == old
            and state["mode"] == "closed"
            and state["stage"] == "accepted"
            and facts["actor"] == "operator"
            and facts["decision"] == "approve"
            and facts["reviewed_hash"] == digest(answer) == facts["proof"]["candidate"]
            and facts["evidence"]["binding"]["adapter"] == "antigravity-acp"
            and answer["batch"] == "resp-4/D054/L11-12"
            and seed["fixed"]["source"]["rows"] == [pairs[11], pairs[12]],
            "0.4 已批准报告与本副本不符",
        )
    issues = [
        {"line": row["line"], "note": row["note"]}
        for row in answer["rows"]
        if row["verdict"] != "大意相符"
    ]
    require(any(r["line"] == 12 and "编号" in r["note"] for r in issues), "缺少第 12 行的编号疑点")
    return {
        "instance": previous["instance_id"],
        "revision": previous["revision"],
        "last_stop": previous["last_stop"],
        "last_batch": receipts[-1]["batch_id"],
        "last_effect": receipts[-1]["effect_id"],
        "executor": previous["plan"]["adapter"],
        "review": {
            "batch_id": answer["batch"],
            "effect_id": facts["reviewed_hash"],
            "executor": "antigravity-acp",
            "journal": trace["last_hash"],
        },
        "issues": issues,
    }


def _read(home):
    snapshot = load(CHECKPOINT)
    root = Path(home).absolute() / "哲学著作首版中译"
    require(root.is_dir() and root.resolve() == root, "书库副本须为独立目录")
    book = _book(_lines(root, snapshot, "book"), snapshot)
    rows = _pages(_lines(root, snapshot, "source"))
    pairs = _pairs(rows, {i: line for i, line in _lines(root, snapshot, "D054") if 6 <= i <= 12})
    return book, rows, pairs, _history(home, pairs)


def _check_parent(definition, parent):
    seq = definition.get("sequence") if isinstance(definition, dict) else None
    require(
        type(seq) is list
        and len(seq) == 2
        and all(
            type(step) is dict and step.get("scope") == list(SCOPES[i])
            for i, step in enumerate(seq)
        )
        and {step.get("host") for step in seq} == {"codex", "antigravity"},
        "译校批次或宿主次序无效",
    )
    if parent is not None:
        require(
            type(parent) is dict
            and set(parent) == {"event", "host", "candidate", "receipt", "batch", "last_paragraph"}
            and parent["host"] == seq[0]["host"]
            and parent["batch"] == _batch(0)["id"]
            and all(
                type(parent[k]) is str and re.fullmatch("[0-9a-f]{%d}" % size, parent[k])
                for k, size in (("event", 32), ("candidate", 64), ("receipt", 64))
            ),
            "缺少已核对的前批事件、摘要或合入凭据",
        )
        _translation(85, parent["last_paragraph"])


def _seed(home, definition, parent, attempt):
    _check_parent(definition, parent)
    book, rows, pairs, history = _read(home)
    part = int(parent is not None)
    batch = _batch(part)
    source = dict(
        attempt=attempt,
        batch=batch,
        rows=[rows[n] for n in batch["paragraphs"]],
        pairs=[pairs[n] for n in batch["lines"]],
        glossary=book["glossary"],
        cursor=book["cursor"],
        previous=parent["last_paragraph"] if parent else book["paragraph83"],
    )
    previous = (
        {
            "batch_id": parent["batch"],
            "effect_id": parent["receipt"],
            "executor": parent["host"],
            "candidate": parent["candidate"],
        }
        if parent
        else history["review"]
    )
    scope_id = digest(["edition", history["instance"], "resp-4", "D054"])
    view = dict(
        instance=scope_id,
        revision=part,
        previous_executor=previous["executor"],
        batches=[{"id": previous["batch_id"]}, batch],
        receipts=[previous],
        last_stop={"reason": "none"} if parent else history["last_stop"],
        quote_history={k: v for k, v in history.items() if k != "issues"},
        context=(
            "revision 仅计已合入的副本译校批次。0.2 人工暂停、0.4 已接受的引文核校记录"
            "均不代表译段完成。冻结书稿到 §83。"
        ),
    )
    expected = dict(
        instance=scope_id,
        revision=part,
        previous_executor=view["previous_executor"],
        last_batch=previous["batch_id"],
        last_effect=previous["effect_id"],
        stop_reason=view["last_stop"]["reason"],
        next_batch=batch["id"],
    )
    seed = dict(
        base=dict(instance=scope_id, batch=batch, revision=part),
        definition05=definition,
        fixed=dict(source=source, handoff=dict(view=view, expected=expected)),
        issues=history["issues"],
        mode="live",
        model_limit=1,
        required=["answer", "evidence", "proof", "decision", "reviewed_hash"],
        grants={
            "edition.prepare": "local",
            "edition.translate": "model",
            "edition.verify": "local",
            "human.review": "decision",
        },
    )
    if parent:
        seed["predecessor"] = parent
    return seed


def _han(text):
    return len(re.findall(r"[\u3400-\u9fff]", text))


def _translation(n, value):
    """Validate a paragraph fragment, counting body text separately from annotations."""
    require(
        type(value) is str
        and 0 < len(value) <= 2200
        and not re.search(r"<!|<\?|xmlns|〔PA\d|&(?:#|lt;|gt;)", value),
        f"§{n} 含非法标记或辅助版页码",
    )
    try:
        root = ET.fromstring("<p>" + value + "</p>")
    except ET.ParseError as error:
        raise ValueError(f"§{n} XML 不完整") from error
    for el in root.iter():
        if el is root:
            continue
        require(el.tag in ("i", "br", "m", "fn"), f"§{n} XML 标签超出白名单")
        if el.tag == "fn":
            require(
                el.attrib == {"n": "译注"}
                and "".join(el.itertext()).strip().startswith("译注")
                and el in root
                and el.find(".//m") is None,
                "译注须标明来源，不能包含分页标记",
            )
        elif el.tag == "m":
            require(
                el.attrib == {"pdf": "278", "print": "248"} and not len(el) and not el.text,
                "页标位置或属性错误",
            )
        elif el.tag == "br":
            require(not el.attrib and not len(el) and not el.text, "换行不能带属性或内容")
        else:
            require(not el.attrib and "".join(el.itertext()).strip(), "强调不可为空或带属性")
    markers = root.findall(".//m")
    require(len(markers) == int(n == 87), f"§{n} 跨页标记缺失、重复或多余")

    def body(node):
        # A page may turn in an italic phrase, never inside a translator annotation.
        yield node.text or ""
        for child in node:
            if child.tag == "m":
                yield "\0"
            elif child.tag != "fn":
                yield from body(child)
            yield child.tail or ""

    text = "".join(body(root))
    if n == 87:
        require(all(_han(page) for page in text.split("\0")), "§87 须在正文中间标明跨页")
    if n == 84:
        require(
            not (root.text or "").strip()
            and len(root)
            and root[0].tag == "i"
            and not (root[0].tail or "").strip()
            and all(el.tag == "fn" for el in root[1:]),
            "§84 小标题须完整使用 i 标记",
        )
    minimum = {84: 3, 85: 20, 86: 90, 87: 60}[n]
    require(_han(text) >= minimum, f"§{n} 正文少于 {minimum} 个汉字，须提交整段译文")


def _review_row(material, row):
    n = material["paragraph"]
    require(
        type(row) is dict
        and set(row) == {"paragraph", "latin", "translation", "note", "issue"}
        and type(row["paragraph"]) is int
        and row["paragraph"] == n,
        "译文段序、段号或字段不符",
    )
    latin = row["latin"]
    require(
        type(latin) is str
        and 5 <= len(latin.strip()) <= len(latin) <= 45
        and latin in material["latin"]
        and re.search("[a-zA-Z]", latin),
        f"§{n} 原文连续短引不符",
    )
    _translation(n, row["translation"])
    note, issue = row["note"], row["issue"]
    require(type(note) is str and _han(note) >= 10 and len(note) <= 400, f"§{n} 须说明译义判断理由")
    require(
        type(issue) is str and len(issue) <= 400 and (issue == "" or _han(issue)),
        f"§{n} 须说明疑点，确无疑点可留空",
    )
    if n == 87:
        require(
            re.search("编号|条号|条次|序号|数字|序数|第[五5几]条|numéro", issue)
            and re.search("待|疑|未|缺|模糊|不[明确定足详清可]|无法|难|无从|不宜", issue),
            "§87 必须保留 D054 第 12 行的编号待核疑点",
        )


class Edition:
    """Prepare a bounded source batch and validate a candidate before human review."""

    name = "edition"
    flow_path = ROOT.parent / "business05" / "edition-flow.json"
    claim_status = "只在工作副本逐段译校。此前引文命中与译稿合入分开记录。"
    confirm_status = "当前仅支持下发的两个段落，须提交实译和理由。保留编号疑点，人工复核前不合入。"
    claim_next = (
        "请复述上一次停止、引文核对与副本译校进度，用 confirm 提交 event、token、ack。"
        "ack 从 view 取 instance、整数 revision、previous_executor，"
        "last_batch 和 last_effect 取 receipts 的最后一条 batch_id 和 effect_id，"
        "stop_reason 取 last_stop.reason，next_batch 取 batches 最后一项 id。"
    )
    progress_next = "仅核对了辅助引文。仍须翻译本批每个完整段落，并说明语义判断依据。"

    @staticmethod
    def progress(source, args):
        return Translation.progress({"rows": source["pairs"]}, args)

    def seed_for(self, home, definition, predecessor):
        return _seed(home, definition, predecessor, uid())

    @staticmethod
    def scope(seed, legacy_flow=None):
        return digest(["edition", seed["base"]["instance"], seed["base"]["batch"]["id"]])

    @staticmethod
    def size(seed):
        return len(seed["fixed"]["source"]["rows"])

    @staticmethod
    def check_scope(scope):
        require(
            type(scope) is list and all(type(n) is int for n in scope) and tuple(scope) in SCOPES,
            "本副本只授权 §84–85 或 §86–87",
        )

    @staticmethod
    def check_sequence(steps):
        require(
            tuple(tuple(step["scope"]) for step in steps) == SCOPES,
            "译校须从 §84 开始，按原段序接续至 §87",
        )

    @staticmethod
    def handoff_result(answer):
        return {"batch": answer["batch"], "last_paragraph": answer["rows"][-1]["translation"]}

    @classmethod
    def authorized_scope(cls, seed):
        expected = _batch(int(seed.get("predecessor") is not None))
        material = seed["fixed"]["source"]
        require(
            seed.get("business05", cls.name) == cls.name
            and seed["base"]["batch"] == expected
            and material["batch"] == expected
            and [r["paragraph"] for r in material["rows"]] == expected["paragraphs"]
            and [r["line"] for r in material["pairs"]] == expected["lines"],
            "段序或辅助行不符",
        )
        return expected["paragraphs"]

    @staticmethod
    def bind(seed, flow):
        human = describe(ROOT, "human.review")
        spec = human["spec"]
        require(spec["kind"] == "human" and spec["effect"] == "decision", "人工复核包不符")
        actions = {
            "edition.prepare": {"needs": [], "writes": ["request"], "event": "prepared"},
            "edition.translate": {
                "needs": ["request"],
                "writes": ["answer", "evidence"],
                "event": "translated",
            },
            "edition.verify": {
                "needs": ["answer", "evidence"],
                "writes": ["proof"],
                "event": "verified",
            },
            "human.review": {
                "needs": spec["needs"],
                "writes": list(spec["writes"]),
                "event": spec["event"],
            },
        }
        contract = {"actions": actions, "final_requires": seed["required"]}
        validate(flow, contract)
        return {**seed, "contract": contract, "packages": {"human.review": human}, "protocol": 1}

    @staticmethod
    def prepare(rt):
        def request(action, seed, facts, token):
            require(action == "edition.prepare", "译校须先准备本批底本")
            source = seed["fixed"]["source"]
            work = {**source, "batch": source["batch"]["id"]}
            rules = (
                "按 AT VII 拉丁文本逐段重译并核校，保留原文语气、逻辑和术语。rows 是本批完整段落，"
                "pdf_lines 为物理页、起行、止行。"
                "pairs 是异版 D054 辅助对照，不照抄，不把 PA 页码带入译文。"
                "apparatus 是页底校记的原始 OCR，可能有错行。不要译入正文或作为正文引文。"
                "检查段界、论证与否定的范围、代词指向、术语复现，说明译法差异。"
                "有证据的异文、互见和版次信息可作译注，出处或字形不清时记入疑点。"
                "cursor 始终指冻结书稿 §83，previous 是本批前一段。不得推断已经复查其他底本或原印。"
                '正文每段只交 XML 片段，允许 <i>强调</i>、<br/>、<fn n="译注">译注…</fn>。'
                "§84 用 <i>小标题</i>，§85 是整段；§86 合并辅助行 8–11 为一段，"
                "§87 按底本在正文中间且仅一次插入 " + PAGE + "，其余段不加页标。"
                "编号证据不清，须在 §87 的 issue 明示编号待核，不擅自定号。只做本批，不翻译 §88。"
                "§84–87 正文分别至少 3、20、90、60 个汉字，译注不计入正文。"
            )
            return {"request": {"prompt": rules + "\n" + encode(work)}}

        return rt.step(request)

    @staticmethod
    def check(home, seed):
        current = _seed(
            home, seed["definition05"], seed.get("predecessor"), seed["fixed"]["source"]["attempt"]
        )
        require(
            all(encode(seed[k]) == encode(current[k]) for k in ("base", "fixed", "issues")),
            "冻结材料、断点、引文记录或交接内容已改变",
        )
        return current["fixed"]["source"]

    @staticmethod
    def check_ack(handoff, ack):
        require(
            type(ack) is dict and encode(ack) == encode(handoff["expected"]), "译校交接回执不符"
        )

    @staticmethod
    def confirm_next(checking):
        if checking:
            return "只核对原文与引文，用 progress 提交本批 pairs 的逐字短引，不提交译校候选。"
        return (
            "用 submit 交 event、token、answer。answer 只含原 attempt、batch 以及按段序的 rows。"
            "每段只含 paragraph 整数、latin 原段 OCR 连续短引 5–45 字符、translation 整段实译、"
            "note 中文语义校记（至少十个汉字，最多四百字符）、"
            "issue 疑点（最多四百字符，无则空串）。"
            "可用 progress 在同一辅助行 pairs 中核实 line、latin 和 chinese，各取连续 5–45 字符。"
        )

    @staticmethod
    def validate(data, source, answer):
        require(
            encode(data) == encode(source)
            and type(answer) is dict
            and set(answer) == {"attempt", "batch", "rows"}
            and answer["attempt"] == source["attempt"]
            and answer["batch"] == source["batch"]["id"]
            and type(answer["rows"]) is list
            and len(answer["rows"]) == len(source["rows"]) == 2,
            "材料、尝试、批次或段数不符",
        )
        for material, row in zip(source["rows"], answer["rows"]):
            _review_row(material, row)

    @staticmethod
    def proof(source, answer):
        return dict(
            paragraphs=source["batch"]["paragraphs"],
            matched_quotes=len(answer["rows"]),
            unresolved=[r["paragraph"] for r in answer["rows"] if r["issue"]],
            verification="structure_and_quotes_only",
        )

    @staticmethod
    def resume_info(seed, progress):
        counted = Translation.resume_info(seed, progress)["matched"]
        return {
            "matched": counted,
            "paragraphs": seed["base"]["batch"]["paragraphs"],
            "note": "辅助行引文匹配不等于译文已提交。须按本批段号完成逐段译校。",
        }
