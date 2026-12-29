"""Count whitespace-delimited segments per quote. No tokenization or spelling correction."""
import json
import sys

request = json.load(sys.stdin)
counts = [len(row["latin"].split()) for row in request["inputs"]["candidate.rows"]]
print(json.dumps({"token": request["token"], "result": {"latin_counts": counts}}))
