"""Public, fictional materials for the P5 rehearsal. No progress or approvals here."""

from kernel03.graph import digest, require
from verification import book05, volume05

BASELINE = "b96e1950b8d5f90abf0b33ee190b2c1f20747a14"
PROGRAM = "1e696cd55a0e76b36673110326f4340ac71718d7b162d5a702e6b46af4db05dd"
RELEASE = "279c44b299dd6863398051e85de5d3a1948489ed45af123f42aa879398191f4b"
CASES = ("estuary", "city", "letter")


def sample(name):
    """Build fresh inputs. Only the package and template are taken from the shared scheme."""
    require(name in CASES, "只允许三份预制材料")
    if name == "estuary":
        project = volume05.sample(RELEASE)
        return project, book05.charter(project)
    if name == "city":
        title, author = "小城的改变", "孟晓"
        sections = [
            (
                "bank",
                "一 街角",
                [
                    "A tide of change reaches the city.",
                    'The old shop opens again.<fn n="1">It once sold hats.</fn>',
                ],
            ),
            ("square", "二 广场", ["The tide spreads to the square."]),
            ("east", "三 新街", ["The children draw a map."]),
        ]
        limit = dict(units=3, pages=2, bytes=256)
        glossary = {"tide": "潮流"}
        reasons = {"tide": "本书写社会变迁，用潮流表示趋势。"}
        refs = [dict(id="shop", title="街区档案《帽店旧账》", section="bank", number=2)]
        thread = "44444444-4444-4444-8444-444444444444"
        rules = "city-proof-2"
    else:
        title, author = "一封家信", "周禾"
        sections = [("bank", "正文", ["It rained today.", "I will come home on Friday."])]
        limit = dict(units=2, pages=1, bytes=128)
        glossary, reasons, refs = {}, {}, []
        thread = "55555555-5555-4555-8555-555555555555"
        rules = "plain-proof-1"
    chapters, pages = [], []
    for i, (section, heading, lines) in enumerate(sections, 1):
        chapters.append(dict(id=section, title=heading))
        parts = [
            dict(section=section, number=n, text=line, end=True) for n, line in enumerate(lines, 1)
        ]
        pages.append(dict(pdf=i, printed=str(i), parts=parts))
    count = sum(len(page["parts"]) for page in pages)
    project = dict(
        instance=name,
        title=title,
        author=author,
        chapters=chapters,
        source=dict(pages=pages),
        through=count,
        glossary=glossary,
        limits=limit,
        release=RELEASE,
        host="codex",
        thread=thread,
        roles={k: name + "-" + k for k in ("reviewer", "approver", "writer", "compiler")},
    )
    charter = dict(
        version=1,
        template="annotated-zh/1",
        project=digest(project),
        terms=reasons,
        bibliography=refs,
        roles={k: name + "-" + k for k in ("auxiliary", "collation", "owner", "archivist")},
        tracks=dict(
            auxiliary=dict(first=1, last=count, rules=name + "-aux-1"),
            collation=dict(first=1, last=count, rules=rules),
        ),
    )
    return project, charter


TEXTS = {
    "estuary": volume05.TEXTS,
    "city": [
        "变革的潮流涌入小城。",
        '老店又开张了。<fn n="1">这家店以前卖帽子。</fn>',
        "这股潮流传到了广场。",
        "孩子们画了一幅地图。",
    ],
    "letter": ["今天下雨了。", "我星期五回家。"],
}

# These are independent, prepared submissions, not transformations of the approved text.
AUXILIARY = {
    "city": [
        "变革的潮流来到城里。",
        '老铺重新开业。<fn n="1">从前卖的是帽子。</fn>',
        "潮流蔓延到了广场。",
        "孩子们绘制了一张地图。",
    ],
    "letter": ["今日有雨。", "周五我就回家。"],
}
PROOFS = {
    "city": [
        ("tide of change", "变革的潮流", "底本有 change 限定。", "非引文。", "指社会趋势。"),
        ("sold hats", "卖帽子", "过去时见注一。", "对照帽店旧账。", "帽店指原有商铺。"),
        ("the square", "广场", "有定冠词。", "非引文。", "承前指同一股潮流。"),
        ("a map", "一幅地图", "不定冠词单数。", "非引文。", "地图为绘画对象。"),
    ],
    "letter": [
        ("rained", "下雨了", "过去时已体现。", "信中直接叙事。", "天气为雨。"),
        ("on Friday", "星期五", "回家在将来。", "写信人自述。", "星期五是归期。"),
    ],
}

# Semantic review remains a separate, explicit simulated decision in every case.
REVIEWS = {
    "estuary": [
        ("潮水携籽，芦苇随风弯腰。", "跨页句和跨页注均齐。"),
        ("夜间退潮。", "时间和方向均保留。"),
        ("潮汐从东边来，小船靠岸。", "船名在木板上的注释保留。"),
    ],
    "city": [
        ("变革抵达，老店重开。", "注一的旧时营生保留。"),
        ("广场承接前一章的变化。", "地点与传播方向均齐。"),
        ("孩子们绘图。", "主体、动作及地图均齐。"),
    ],
    "letter": [("写信人谈天气和回家计划。", "今日与星期五分别保留。")],
}
