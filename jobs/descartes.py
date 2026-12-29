"""Small read-only review from the 0.1 historical snapshot, separate from the formal translation."""

import json
import re
from pathlib import Path

from config import TRANSLATION_DIR
from jobs.edition.snapshot import check, read, resolve, verify
from kernel.engine import digest

BASE = Path(__file__).resolve().parents[1]
# Literal OCR boundaries. These are data anchors, not normalized Latin or edition correspondences.
EDGES = (
    "Oppofui me primis",
    "Itaque, quôd ea",
    "Et hsec unica",
    "Neque dici débet",
    "Et quamvis ignis",
    "Quôd verô in quartâ",
    "Supereft facramentum",
)
VERDICTS = ("大意相符", "疑有出入", "证据不足")
INSTRUCTION = (
    "核对笛卡尔《第一哲学沉思录》第四组答辩。逐条比较 AT VII 拉丁文 OCR 与巴黎 1641 辅助中译，"
    "可能有识别错误和版本差别。每行返回一条中文核校意见，指出一个具体词义、句法或语气问题。"
    "latin 和 chinese 各原样连续摘录该行的 5–45 个字符，保留 OCR 拼写和标点，不能修复引文。"
    "verdict 用大意相符、疑有出入或证据不足。note 写 15–100 字理由，证据不足要说清原因。"
    "保持输入行序，原样带回 attempt 与 batch。仅输出约定 JSON。不得使用工具。"
)


def obj(fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


STRING = {"type": "string"}
SCHEMA = obj(
    {
        "attempt": STRING,
        "batch": STRING,
        "rows": {
            "type": "array",
            "items": obj(
                {
                    "line": {"type": "integer"},
                    "latin": STRING,
                    "chinese": STRING,
                    "verdict": {"type": "string", "enum": list(VERDICTS)},
                    "note": STRING,
                }
            ),
        },
    }
)


class Review:
    """Build bounded review requests from the original D054 snapshot."""

    def __init__(self, root: Path | None):
        self.root = root

    def plan(self) -> dict:
        """Verify the material, then pin OCR boundaries and the three historical batches."""
        policy = read(TRANSLATION_DIR / "automation.json")
        state = read(TRANSLATION_DIR / "checkpoint.json")
        profile = read(TRANSLATION_DIR / "translation.json")
        lifecycle = read(TRANSLATION_DIR / "lifecycle.json")
        manifest = read(TRANSLATION_DIR / "project-files.json")
        check(policy["protocol"] == state["protocol"] == "0.1", "协议版本不符")
        check(
            policy["definition"] == state["definition"]
            and policy["revision"] == profile["revision"] == state["definition_revision"],
            "定义不符",
        )
        track = profile["tracks"]["deep_review"]
        check(
            track["result"] == "review_report" and track["may_advance_formal"] is False,
            "仅允许核校报告",
        )
        verify(self.root, state, profile, policy["current_project_policy"], manifest)
        job = state["next"]["when_reconciled_and_enabled"]
        check(
            job["candidate_ref"] == "D054"
            and job["section"] == "resp-4"
            and job["protect_first_paragraphs"] == 83,
            "样本定位不符",
        )

        def path(key):
            return resolve(self.root.resolve(), state["refs"][key])

        lines = path("D054").read_text("utf-8-sig").splitlines()
        pages = read(path("source"))["pages"]
        latin = {p["pdf"]: " ".join(p["wikitext"].split()) for p in pages if p["pdf"] in (277, 278)}
        cut = latin[277].index("Quôd verô in quartâ")
        # Remove the intervening apparatus and running head on the one cross-page paragraph.
        body = (
            latin[277][: latin[277].index(r"\2 Apres", cut)].rstrip()
            + " "
            + latin[278][latin[278].index("errore qui committitur") :]
        )
        positions = [body.index(anchor) for anchor in EDGES]
        check(positions == sorted(positions), "底本边界次序不符")
        self.pairs = {
            n: {"line": n, "chinese": lines[n - 1], "latin": body[a:b].strip()}
            for n, (a, b) in enumerate(zip(positions, positions[1:]), 7)
        }
        batches = []
        for start, printed, aux in [
            (7, "247", "346"),
            (9, "247", "346–347"),
            (11, "247–248", "347"),
        ]:
            batches.append(
                {
                    "id": f"resp-4/D054/L{start}-{start + 1}",
                    "lines": [start, start + 1],
                    "AT_VII": printed,
                    "PA": aux,
                }
            )
        fingerprint = digest(
            [policy, lifecycle, profile, manifest, state, INSTRUCTION, SCHEMA, self.pairs]
        )
        return {
            "definition": policy["definition"],
            "task": job["task_id"],
            "track": "deep_review",
            "flag": "candidate_found",
            "action": job["action"],
            "effect": track["result"],
            "adapter": "codex-app-server",
            "input_revision": fingerprint,
            "validator": "review-quotes-v1",
            "batches": batches,
        }

    def request(self, batch: dict, attempt: str) -> dict:
        """Send only the selected rows with the fixed review contract."""
        data = {
            "attempt": attempt,
            "batch": batch["id"],
            "AT_VII": batch["AT_VII"],
            "PA": batch["PA"],
            "rows": [self.pairs[n] for n in batch["lines"]],
        }
        return {
            "prompt": INSTRUCTION + "\n" + json.dumps(data, ensure_ascii=False),
            "schema": SCHEMA,
        }

    def validate(self, batch: dict, attempt: str, result: dict) -> None:
        """Reject mismatched attempts, out-of-order rows and unsupported quotations."""
        check(
            set(result) == {"attempt", "batch", "rows"}
            and result["attempt"] == attempt
            and result["batch"] == batch["id"],
            "回执编号不匹配",
        )
        rows = result["rows"]
        check([r["line"] for r in rows] == batch["lines"], "行号缺失、乱序或重复")
        for row in rows:
            check(set(row) == {"line", "chinese", "latin", "verdict", "note"}, "报告字段不完整")
            pair = self.pairs[row["line"]]
            for field in ("chinese", "latin"):
                excerpt = row[field]
                check(
                    isinstance(excerpt, str)
                    and 5 <= len(excerpt.strip()) <= 45
                    and excerpt in pair[field],
                    f"第 {row['line']} 行 {field} 引文未命中",
                )
            check(
                row["verdict"] in VERDICTS
                and 15 <= len(row["note"].strip()) <= 100
                and re.search("[一-鿿]", row["note"]),
                "缺少中文核校结论",
            )
