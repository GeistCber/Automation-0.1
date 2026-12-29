"""Validate the returned lines, bilingual quotes, verdicts and the actual transport evidence."""
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from jobs.descartes import Review
from kernel03.graph import digest,require

packet = json.load(sys.stdin)
data = packet["inputs"]
source, answer, evidence = data["source"],data["answer"],data["evidence"]
job = Review(None)
job.pairs = {r["line"]:r for r in source["rows"]}
job.validate(source["batch"],source["attempt"],answer)
binding, transport = evidence["binding"],evidence["transport"]
expected = "codex-app-server" if source["mode"]=="live" else "offline"
require(binding["adapter"]==expected and binding["thread"] and binding["ephemeral"] is True
        and transport["turn"] and transport["status"]=="completed" and
        "item/completed:agentMessage" in transport["observed"] and
        transport["observed"][-1]=="turn/completed", "缺少完整回执")
proof = {"candidate":digest(answer),"source":digest(source),"evidence":digest(evidence),
         "lines":source["batch"]["lines"],"matched_quotes":2*len(answer["rows"])}
print(json.dumps({"token":packet["token"],"result":{"proof":proof}}))
