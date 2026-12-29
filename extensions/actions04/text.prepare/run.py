"""Create the prompt from just this batch's frozen bilingual rows."""
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from jobs.descartes import Review
from jobs.review04 import make_request

packet = json.load(sys.stdin)
source = packet["inputs"]["source"]
job = Review(None)
job.pairs = {r["line"]:r for r in source["rows"]}
request = make_request(job,source)
print(json.dumps({"token":packet["token"],"result":{"request":request}}))
