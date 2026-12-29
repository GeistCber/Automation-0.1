"""Opt-in offline release. Reuse the reviewed V1 edition engine and change one check."""

from hashlib import sha256

from actions04.host import ROOT
from jobs.edition import memory, schema
from jobs.edition.adapter import Edition
from jobs.registry import Job
from kernel03.graph import require


# Bind the inherited V1 business implementation, independent of the active default.
DEPENDENCIES = {
    "edition/adapter.py": "b2350659f916849df419b25d4ac8d71f127754ea4791b8ed9296167f46eb86cd",
    "edition/compare.py": "e4071d921180657e4dd83c43efd6d7707da9c7eced0003d198b9ae821168c06c",
    "edition/memory.py": "35c56ea39f120199078f06ed200295d841f8e62fa3ff3228a59171794544d16b",
    "edition/schema.py": "3194b00aa4ec4741c04e00b064cac157f41023fddfc9d974eb1627621d8f88aa",
    "translation.py": "704c475936c96869b9160f4a67f72ade425fabb0ec30784eea6eb637ad375ffb",
    "translation_schema.py": "a432d7f2873cf955c667af9a27426566e1f983e450f24df46dd576ddbde63a11",
    "schema.py": "21cec7dc66e2e6f863b3a675df2558f54716609f7df23f1ca9b7e9df7a27a1ff",
}


class EditionV2(Edition):
    @staticmethod
    def validate(data, source, answer):
        Edition.validate(data, source, answer)
        require(
            all("本段待修订" not in row["note"] for row in answer["rows"]),
            "译校扩展 2.0.0 拒收含“本段待修订”的测试校记",
        )


def job():
    for name, expected in DEPENDENCIES.items():
        path = ROOT.parent.parent / "jobs" / name
        require(
            path.is_file() and path.resolve() == path and path.stat().st_nlink == 1,
            "缺少受信的 V1 业务文件 " + name,
        )
        data = path.read_bytes().replace(b"\r\n", b"\n")
        require(sha256(data).hexdigest() == expected, "译校扩展 V1 依赖已变 " + name)
    return Job(lambda *_: EditionV2(), schema.SUBMIT, schema.PROGRESS, memory)
