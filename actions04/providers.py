"""Resolve a frozen logical action to an explicitly granted physical package."""

from actions04.host import Host, describe
from kernel03.graph import require


class ProviderHost(Host):
    def bind(self, seed, graph, *, providers=None):
        bound = super().bind(seed, graph)
        if not providers:
            return bound
        packages = bound["packages"]
        bound["grants"] = dict(seed["grants"])
        require(
            len(set(providers.values())) == len(providers)
            and set(providers).issubset(packages)
            and set(providers.values()).isdisjoint(seed["grants"]),
            "执行者绑定冲突",
        )
        for slot, name in providers.items():
            old = packages[slot]["spec"]
            lock = describe(self.root, name)
            new = lock["spec"]
            require(
                all(new[k] == old[k] for k in ("api", "kind", "effect", "writes", "event"))
                and new["needs"] == old["needs"] + ["handoff"]
                and "handoff" in seed["fixed"],
                "执行者不符合原有动作约定",
            )
            # Both lookups must point to the same pinned package. A plain Host will
            # reject the physical id at the logical slot before claiming anything.
            packages[slot] = packages[name] = lock
            bound["grants"][name] = bound["grants"][slot]
        return {**bound, "providers": dict(providers)}

    def _perform(self, db, s, **options):
        seed = db.inputs(s)
        slot = s["pending"]["action"]
        target = seed.get("providers", {}).get(slot, slot)
        if target != slot:
            require(
                seed["packages"][slot] == seed["packages"][target]
                and seed["grants"][slot] == seed["grants"][target],
                "绑定与授权不匹配",
            )
            # Only the host lookup is projected. Runtime.claim still sees the
            # original state, action, revision, token and unmodified graph.
            s = {**s, "pending": {**s["pending"], "action": target}}
        return super()._perform(db, s, **options)
