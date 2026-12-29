"""Human-readable read-only view, independent of a desktop assistant."""

from datetime import datetime


def local(stamp):
    if not stamp:
        return "尚无"
    return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


def render(row):
    names = {
        "starting": "正在开始",
        "sleeping": "等待下一次额度检查",
        "wait_exit": "额度已可用，等 Codex 和桌面端完全退出，再重新查额度",
        "wait_quota": "额度不足，原暂停点保留",
        "retry_read_only": "读取失败或额度受限，等待复查",
        "completed": "已完成本批并回读核验，不会重发",
        "needs_review": "已阻止自动续做，需检查现场",
    }
    read = row.get("last_read", {})
    quota = read.get("quota", {})
    windows = quota.get("windows", {})
    lines = [
        "Automation 0.2    Windows 独立接手记录",
        "",
        names.get(row["decision"], row["decision"]),
        f"最近唤醒    {local(row.get('at'))}    第 {row.get('seq', 0)} 次",
        f"最近取得额度    {local(read.get('checked_at'))}",
    ]
    for label, title in (
        ("Weekly Limit Remaining", "每周"),
        ("Five Hour Limit Remaining", "五小时"),
    ):
        if label in windows:
            w = windows[label]
            lines.append(
                f"Gemini {title}额度    "
                + (f"{w['remaining']:g}%    重置时间 {local(w['reset'])}" if w else "未启用此窗口")
            )
    desktop = row.get("controller", "windows_trial") == "windows_trial"
    if desktop:
        lines += [
            "",
            "Codex 与桌面进程在额度查询前后均未检出的首次记录",
            local(row.get("exit_checked")),
        ]
    if row.get("error"):
        lines.append("最近异常    " + row["error"])
    receipt = row.get("receipt", row.get("checkpoint", {}))
    if receipt.get("phase") == "verified":
        lines += [
            "",
            "本批报告已核验    " + receipt["batch"],
            "反重力模型    " + receipt["model"],
            "回执编号    " + receipt["effect"],
        ]
        if desktop:
            lines.append(
                "执行结束时未检出 Codex    "
                + ("是" if row.get("after_work", {}).get("absent") else "未确认")
            )
    elif row["decision"] != "needs_review":
        lines += [
            "",
            "待核范围    " + receipt.get("next", "待确认"),
            "最早按时复查    " + local(row.get("next_read")),
        ]
        if desktop:
            lines.append("首次检测到桌面端完全退出时会提前实查一次。")
    return "\n".join(lines)
