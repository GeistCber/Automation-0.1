"""One model command in a fresh, read-only, ephemeral Codex App Server thread."""
import json
import sys
from pathlib import Path

# The host starts a script by absolute path from an unrelated temporary directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from adapters.codex_stdio import Codex


class Refused(RuntimeError):
    """Only fixed, non-sensitive error messages may reach stderr."""


def unpack(packet):
    if (type(packet) is not dict or set(packet) != {"api", "token", "inputs"}
            or type(packet["api"]) is not int or packet["api"] != 1
            or type(packet["token"]) is not str or not packet["token"].strip()
            or type(packet["inputs"]) is not dict or set(packet["inputs"]) != {"request"}):
        raise Refused("动作信封无效，未调用 Codex")
    request = packet["inputs"]["request"]
    if (type(request) is not dict or set(request) != {"prompt", "schema"}
            or type(request["prompt"]) is not str or not request["prompt"].strip()
            or type(request["schema"]) is not dict or request["schema"].get("type") != "object"):
        raise Refused("核校请求或输出约定无效，未调用 Codex")
    return request


def run(packet):
    request = unpack(packet)
    stage = "启动独立 Codex App Server 失败，未发出核校请求"
    try:
        with Codex() as host:
            stage = "无法确认 Codex 额度，未发出核校请求"
            remaining = host.quota()
            if type(remaining) not in (int, float) or not 0 < remaining <= 100:
                raise Refused("Codex 额度不足或未知，未发出核校请求")
            stage = "独立 Codex 临时会话绑定失败，未发出核校请求"
            binding = host.bind()
            if (binding.get("adapter") != "codex-app-server" or binding.get("ephemeral") is not True
                    or not binding.get("thread") or not binding.get("model")):
                raise Refused(stage)
            started = []
            stage = "Codex 核校结果未确认，请先核对执行记录，勿重复派发"
            answer, transport = host.execute(request, started.append)
            observed = transport["observed"]
            if (type(answer) is not dict or not transport["turn"] or started != [transport["turn"]]
                    or transport["status"] != "completed" or type(observed) is not list
                    or "item/completed:agentMessage" not in observed or observed[-1] != "turn/completed"):
                raise Refused(stage)
            return {"token": packet["token"], "result": {
                "answer": answer, "evidence": {"binding": binding, "transport": transport}}}
    except Refused:
        raise
    except Exception:
        # RPC errors may include account or prompt details. Do not forward them.
        raise Refused(stage) from None


def main():
    try:
        packet = json.load(sys.stdin)
    except (ValueError, OSError):
        print("输入不是有效 JSON，未调用 Codex", file=sys.stderr)
        return 2
    try:
        print(json.dumps(run(packet), ensure_ascii=False, allow_nan=False))
    except Refused as exc:
        print(exc, file=sys.stderr)
        return 2
    except (ValueError, OSError):
        print("模型回执输出失败，请先核对执行记录，勿重复派发", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
