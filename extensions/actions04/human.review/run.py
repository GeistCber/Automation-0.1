"""Consume an explicit, entry-bound operator response. Never infer approval from time or text."""
import sys
import json
import hashlib

packet = json.load(sys.stdin)
decision = packet["decision"]
data = packet["inputs"]
stamp = hashlib.sha256(json.dumps(data["answer"],ensure_ascii=False,sort_keys=True,
                                  separators=(",",":"),allow_nan=False).encode()).hexdigest()
if (data["proof"]["candidate"] != stamp or decision["choice"] not in ("approve","reject")
        or decision["actor"] not in ("operator","simulation")):
    raise ValueError("复核内容或决定不一致")
print(json.dumps({"token":packet["token"],"result":{"decision":decision["choice"],
                 "actor":decision["actor"],"reviewed_hash":stamp}}))
