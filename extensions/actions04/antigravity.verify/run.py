"""Keep the original text and proof contract, verify native ACP receipts locally."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from jobs.descartes import Review
from jobs.handoff04 import check_evidence
from kernel03.graph import digest, require

packet = json.load(sys.stdin)
data = packet["inputs"]
source, answer, evidence = data["source"], data["answer"], data["evidence"]
check_evidence(data["handoff"], evidence)
require(source["mode"] == "live" and data["handoff"]["expected"]["next_batch"] == source["batch"]["id"],
        "交接批次不匹配")
job = Review(None)
job.pairs = {row["line"]:row for row in source["rows"]}
job.validate(source["batch"], source["attempt"], answer)
proof = {"candidate":digest(answer), "source":digest(source), "evidence":digest(evidence),
         "lines":source["batch"]["lines"], "matched_quotes":2*len(answer["rows"])}
print(json.dumps({"token":packet["token"], "result":{"proof":proof}}))
