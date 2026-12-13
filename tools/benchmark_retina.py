"""Offline IVI benchmark. Synthetic accumulating notes and tiny opaque image bytes only."""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vghks_bot.retina_case import all_images  # noqa: E402
from vghks_bot.retina_download.archive import encoded  # noqa: E402
from vghks_bot.retina_workbench import RetinaWorkbench  # noqa: E402

MRN = "DEMO1"


def visits(n):
    dates = [date(2026, 11, 1) - timedelta(days=28 * i) for i in reversed(range(n))]
    events, rows = [], []
    for i, day in enumerate(dates):
        events.append("IVI-V OD " + day.strftime("%Y%m%d"))
        visit = {"mrn": MRN, "case_type": "O", "visit_date": day.isoformat(), "case_no": str(i + 1),
                 "section_code": "70"}
        rows.append({"visit": visit, "soap": {"soap": "s/p " + ", ".join(events)}})
    return rows


def run(root, n):
    work = RetinaWorkbench(root / "store")
    rows = visits(n)
    base = {"mrn": MRN, "status": "collected"}
    work.library.save_live({**base, "visits": rows}, root)
    order = {"mrn": MRN, "id": "oct", "name": "Microsonography", "selection": "selected",
             "execution_date": rows[-1]["visit"]["visit_date"], "report_status": "ready", "attachments": []}
    timings = {key: [] for key in ("append", "repeat", "full", "timeline")}

    def measure(key, operation, *args, **kwargs):
        start = perf_counter()
        value = operation(*args, **kwargs)
        timings[key].append((perf_counter() - start) * 1000)
        return value

    for index in range(6):
        path = root / str(index)
        data = f"synthetic{index}".encode()
        path.write_bytes(data)
        asset = {"path": path.name, "media_type": "image/jpeg", "sha256": hashlib.sha256(data).hexdigest()}
        order["attachments"].append({**asset, "id": path.name, "status": "ready"})
        change = {**base, "orders": [order], "files": [asset]}
        if not measure("append", work.library.save_live, change, root, incremental=True):
            raise AssertionError("Fresh attachment not saved")
        full = measure("full", work.handle, "read", {"mrn": MRN})
        summary = measure("timeline", work.handle, "read", {"mrn": MRN, "lazy_records": True})
        if len(list(all_images(summary))) != index + 1 or len(summary["events"]) != n:
            raise AssertionError("Unexpected image or IVI count")
        if measure("repeat", work.library.save_live, change, root, incremental=True):
            raise AssertionError("Unchanged attachment caused a revision")
    return {"visits": n, "images": 6, "full_KiB": round(len(encoded(full)) / 1024, 1),
            "timeline_KiB": round(len(encoded(summary)) / 1024, 1),
            "warm_median_ms": {k: round(median(v[1:]), 1) for k, v in timings.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[20, 80, 160])
    args = parser.parse_args()
    if any(not 1 <= n <= 500 for n in args.sizes):
        parser.error("Use 1 to 500 visits per case")
    with patch.object(socket.socket, "connect", side_effect=AssertionError("Offline benchmark")):
        for count in args.sizes:
            with tempfile.TemporaryDirectory() as folder:
                print(json.dumps(run(Path(folder), count)))


if __name__ == "__main__":
    main()
