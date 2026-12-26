"""Bounded, account-local counters. Never retain clinical strings or request URLs."""
from __future__ import annotations

import threading
from collections import Counter, OrderedDict, defaultdict, deque
from contextlib import contextmanager
from math import ceil
from time import perf_counter

from .performance_history import History
from .settings import timestamp


class Performance:
    def __init__(self):
        self.since = timestamp()
        self._lock = threading.Lock()
        self._counts = Counter()
        self._samples = defaultdict(lambda: deque(maxlen=256))
        self._origins = OrderedDict()
        self.history = None

    def attach(self, library, variant, *, readonly=False):
        self.history = History(library.path, variant, readonly=readonly)

    def flush(self):
        if self.history:
            self.history.flush()

    def count(self, name, value=1, *, tool="system", detail="all"):
        with self._lock:
            self._counts[name] += value
        if self.history:
            self.history.record(name, value, tool, detail)

    def observe(self, name, seconds, *, tool="system", detail="all"):
        with self._lock:
            self._samples[name].append(max(0, seconds * 1000))
        if self.history:
            self.history.record(name, seconds, tool, detail)

    def _remember(self, identity, tool):
        self._origins[identity] = tool
        self._origins.move_to_end(identity)
        if len(self._origins) > 4096:
            self._origins.popitem(last=False)

    def published(self, tool, identity):
        # A reader can see a saved result before the producing subscriber wakes.
        with self._lock:
            self._remember(identity, tool)

    def acquisition(self, source, tool, identity, *, detail="other", force=False):
        # Identity is a one-way digest local to the process. Only counts leave it.
        with self._lock:
            self._counts[source] += 1
            prior = self._origins.get(identity)
            if not prior:
                self._remember(identity, tool)
            elif source != "network" and tool != prior:
                self._counts["cross_tool"] += 1
            self._origins.move_to_end(identity)
        if self.history:
            self.history.record(source, 1, tool, detail)
            if prior and source != "network" and tool != prior:
                self.history.record("cross_tool", 1, tool, detail, prior)
            if force:
                self.history.record("forced", 1, tool, detail)

    def snapshot(self):
        with self._lock:
            counts = dict(self._counts)
            samples = {k: sorted(v) for k, v in self._samples.items() if v}
        timings = {k: {"n": len(v), "avg": round(sum(v) / len(v), 1),
                       "p95": round(v[ceil(.95 * len(v)) - 1], 1)} for k, v in samples.items()}
        return {"since": self.since, "counts": counts, "timings": timings}


@contextmanager
def measure(meter, name):
    if meter is None:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        tool = "retina" if name.startswith("retina_") else "cataract" if name == "biometry" else "system"
        if name == "glaucoma_ocr":
            tool = "glaucoma"
        meter.observe(name, perf_counter() - start, tool=tool)


def overview(workspace):
    library = workspace.store.library
    report = workspace.gateway.performance.snapshot()
    report["history"] = workspace.gateway.performance.history.info()
    with library.read_snapshot() as db:
        assets = db.execute("SELECT coalesce(sum(size),0) FROM analysis_assets").fetchone()[0]
    sizes = {"records": library.path, "retina": workspace.retina.library.path}
    report["bytes"] = {"assets": assets}
    for name, path in sizes.items():
        try:
            report["bytes"][name] = path.stat().st_size
        except FileNotFoundError:
            report["bytes"][name] = 0
    cache = workspace.retina.library.folder / "acquisition" / "cache"
    report["bytes"]["acquisition"] = sum(p.stat().st_size for p in cache.glob("*/history.sqlite") if p.is_file())
    return report
