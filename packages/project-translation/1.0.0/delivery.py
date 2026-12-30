"""The only output is a candidate reference. No book, queue or approval writer."""

from kernel03.graph import encode, require


def receipt(home, source, config, io, candidate):
    raw = io.read(home, "candidate.json", config["candidate_bytes"])
    return {
        "file": "candidate.json",
        "bytes": len(raw),
        "sha256": io.fingerprint(raw),
        "segments": candidate.inspect(raw, source, io),
    }


def validate(row, source, answer):
    expected = dict(attempt=source["attempt"], batch=source["batch"]["id"], rows=[row])
    require(encode(expected) == encode(answer), "提交摘要或批次与候选附件不符")


def proof(source, answer):
    require(source["intake"] == "native", "离线收件无原窗凭据")
    return dict(attachment=answer["rows"][0]["sha256"], material=source["manifest"])
