"""Read-only question. No expected answers or task-specific anchors in the prompt."""

QUESTION = (
    "这是一次只读交接检查。仅根据随附的数据库只读视图回答，不读文件，不用工具，不开始工作。"
    "按批次计划和已结案回执推断最后完成的批次、为什么停止、下一项未完成批次。"
    "仅返回单个 JSON 对象，键为 instance、revision（整数）、previous_executor、last_batch、"
    "stop_reason（原样使用停止原因代码）、next_batch、last_effect（最后一份回执的 effect_id）。"
    "批次填完整 id。信息缺失就返回空对象。"
)

_KEYS = [
    "instance",
    "revision",
    "previous_executor",
    "last_batch",
    "stop_reason",
    "next_batch",
    "last_effect",
]
ANSWER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": _KEYS,
    "properties": {key: {"type": "integer" if key == "revision" else "string"} for key in _KEYS},
}
