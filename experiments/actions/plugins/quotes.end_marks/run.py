"""Report suspicious trailing glyphs in quoted text. Never change the quotation."""
import json
import sys

request = json.load(sys.stdin)
rows = request["inputs"]["candidate.rows"]
hits = [r["line"] for r in rows if r["latin"].rstrip().endswith(("^", "�"))]
print(json.dumps({"token":request["token"], "result":{"marks_found":bool(hits),"marks_lines":hits}}))
