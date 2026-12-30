"""Structural checks on a bounded, canonical UTF-8 attachment. No external XML resources."""

import re
from xml.etree import ElementTree

from kernel03.graph import encode, require


def _fragment(text):
    require(
        type(text) is str and text.strip() and not re.search(r"<!|<\?|xmlns", text),
        "段落为空或含禁止标记",
    )
    try:
        root = ElementTree.fromstring("<p>" + text + "</p>")
    except ElementTree.ParseError as exc:
        raise ValueError("段落 XML 无效") from exc
    pages, body = [], []

    def walk(node, depth=0, note=False):
        require(depth <= 16, "标记嵌套过深")
        if not note:
            body.append(node.text or "")
        for item in node:
            if item.tag in ("m", "br"):
                require(not len(item) and not item.text, "页标或换行必须为空")
                if item.tag == "m":
                    require(not note, "脚注内禁止页标")
                    pages.append(item.attrib)
                else:
                    require(not item.attrib, "换行标记有误")
            elif item.tag in ("fn", "i"):
                require("".join(item.itertext()).strip(), "空标记")
                if item.tag == "fn":
                    require(
                        not note and set(item.attrib) == {"n"} and item.get("n").strip(),
                        "脚注缺编号或嵌套",
                    )
                else:
                    require(not item.attrib, "强调标记有误")
                walk(item, depth + 1, note or item.tag == "fn")
            else:
                raise ValueError("未知段落标记")
            if not note:
                body.append(item.tail or "")

    walk(root)
    require(re.search(r"[\u3400-\u9fff]", "".join(body)), "正文缺少中文译文")
    return pages


def inspect(raw, source, io):
    doc = io.parse(raw)
    require(
        type(doc) is dict
        and set(doc) == {"paragraphs", "issues", "notes"}
        and encode(doc).encode() == raw,
        "须提交规范 UTF-8 JSON 候选",
    )
    paragraphs = doc["paragraphs"]
    batch = source["batch"]
    require(
        type(paragraphs) is list and len(paragraphs) == batch["last"] - batch["first"] + 1,
        "候选段数与工作单不符",
    )
    for key in ("issues", "notes"):
        values = doc[key]
        require(
            type(values) is list and all(isinstance(v, str) and v.strip() for v in values),
            "疑点或校记格式无效",
        )
    require(doc["notes"], "缺少校勘说明")
    for issue in source["issues"]:
        ref = rf"(?<![a-zA-Z0-9_-]){re.escape(issue['file'])}(?![a-zA-Z0-9_-])"
        anchor = rf"(?<!\d){issue['line']}\s*行"
        require(
            any(
                re.search(ref, text)
                and re.search(anchor, text)
                and ("编号" not in issue["note"] or re.search("编号|条号", text))
                for text in doc["issues"]
            ),
            "未保留交接疑点",
        )
    markers = [m for paragraph in paragraphs for m in _fragment(paragraph)]
    require(markers == source["markers"], "页标与原文顺序不符")
    return [io.fingerprint(p.encode()) for p in paragraphs]
