"""Synthetic response for the disposable, account-free demonstration."""
import json
import sys

p = json.load(sys.stdin)
data = json.loads(p["inputs"]["request"]["prompt"].split("\n",1)[1])
rows = [{**row,"verdict":"证据不足","note":"仅供离线流程演示使用，不构成真实的文本核校结论。"} for row in data["rows"]]
result = {"answer":{"attempt":data["attempt"],"batch":data["batch"],"rows":rows},
          "evidence":{"binding":{"adapter":"offline","thread":"simulation","ephemeral":True},
                      "transport":{"status":"completed","turn":p["token"],
                                   "observed":["item/completed:agentMessage","turn/completed"]}}}
print(json.dumps({"token":p["token"],"result":result}))
