"""Explicit native transfers. Reuse the immutable series reader, never a prior lease."""

from dataclasses import replace

from kernel03.graph import require


def bundled_job(local):
    job = local("series_plugin.py").bundled_job(local)
    series = job.factory()

    class Handoff(type(series)):
        check_same_session = None
        check_host_handoff = staticmethod(series.check_same_session)

        def seed_for(self, home, definition, predecessor):
            if not definition or "host_handoff" not in definition:
                return super().seed_for(home, definition, predecessor)
            single, folder, scope = self._batch(home, definition, predecessor)
            seed = single.seed_for(folder, dict(definition, scope=scope), None)
            self._paths(seed["fixed"]["source"], single.files.identity)
            if predecessor:
                step = definition["sequence"][predecessor["stage"]]
                require(
                    predecessor["host"] == step["host"]
                    and predecessor["batch"] == step["scope"][0]["batch"],
                    "前序执行者或批次不符",
                )
                handoff = seed["fixed"]["handoff"]
                prior = dict(batch_id=predecessor["batch"], effect_id=predecessor["receipt"])
                handoff["view"].update(
                    previous_executor=step["host"],
                    receipts=[prior],
                    batches=[{"id": prior["batch_id"]}, seed["base"]["batch"]],
                    last_stop={"reason": "merged"},
                )
                handoff["expected"].update(
                    previous_executor=step["host"],
                    last_batch=prior["batch_id"],
                    last_effect=prior["effect_id"],
                    stop_reason="merged",
                )
            return seed

        def check(self, home, seed):
            definition = seed["definition05"]
            if "host_handoff" not in definition:
                return super().check(home, seed)
            single, folder, scope = self._batch(home, definition, seed.get("predecessor"))
            snapshot = single._snapshot(folder, scope)
            original = seed["fixed"]["source"]
            current = self._paths(snapshot, single.files.identity)
            current.update(attempt=original["attempt"], intake="native")
            require(original == current, "换端接续材料已变")
            return home

    def factory(*_):
        return Handoff(series.files, series.materials, series.candidate, series.delivery)

    return replace(job, factory=factory)
