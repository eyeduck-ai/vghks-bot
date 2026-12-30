"""Small, read-only counters for the shell. Nothing here can start a capture."""
from __future__ import annotations

import hashlib
from time import monotonic, time


def summary(work):
    """Keep local job IDs, account IDs, chart identifiers and attachments private."""
    root = work.root
    result = {"context": root.context_token, "sample": monotonic(), "active": [], "notices": []}
    if not work.entered or root.read_only or root.closing:
        return result
    # Only consider already-open local sessions. Do not instantiate workspaces
    # on behalf of a status request, or hold the root lock across worker locks.
    with root.lock:
        opened = tuple(root.workspaces.values())
    groups, notices = {}, []
    for owner in opened:
        if not owner.entered:
            continue
        for module, source in (("cataract", owner.analysis.biometry),
                               ("retina", owner.retina.capture),
                               ("glaucoma", owner.glaucoma_capture)):
            local = owner is work
            tool = module if local else "other"
            for row in source.background():
                state = row["state"]
                if state in {"queued", "running"}:
                    group = groups.setdefault(tool, {"tool": tool, "jobs": 0, "running": 0})
                    group["jobs"] += 1
                    group["running"] += int(state == "running")
                    if local:
                        group["done"] = group.get("done", 0) + row["done"]
                        group["total"] = group.get("total", 0) + row["total"]
                elif state in {"completed", "partial", "failed"} and row["finished_at"]:
                    # The same completion can be observed before and after a
                    # switch. Use an opaque notice key, never an actionable ID.
                    token = hashlib.sha256((root.context_token + row["id"]).encode()).hexdigest()[:24]
                    notices.append((row["finished_at"], token, tool, state))
    now = time()
    result["active"] = list(groups.values())
    result["notices"] = [
        {"key": key, "tool": tool, "state": state, "age": max(0, int(now - finished))}
        for finished, key, tool, state in sorted(notices, reverse=True)[:32]
        if now - finished <= 300
    ]
    return result
