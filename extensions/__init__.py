"""Opt-in automation policies. Importing this package does not start a job."""

import importlib


DEFAULT = "windows_trial"  # Original 0.2 binding without a controller field.


def select(name=DEFAULT):
    """Select an installed, trusted module by local name. Never execute a path from job data."""
    if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
        raise ValueError("无效的唤醒策略名称")
    try:
        policy = importlib.import_module("." + name, __name__)
    except ImportError as exc:
        raise ValueError("未找到本地唤醒策略或依赖") from exc
    if not all(callable(getattr(policy, key, None)) for key in ("tick", "on_error")):
        raise ValueError("唤醒策略必须提供 tick 与 on_error")
    return policy
