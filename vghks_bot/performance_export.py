"""Reconstruct a portable ZIP from allowlisted hourly counters only."""
from __future__ import annotations

import csv
import io
import json
from collections import Counter
from math import ceil
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import __version__
from .performance_history import BOUNDS_MS, DAYS, Hour, window

GUIDE = """VGHKS-bot 效能紀錄

summary.json 為所選日期內的合計、版本、統計涵蓋時段與匯出時的請求設定。
counts.csv 為每小時的筆數。timings.csv 為每小時的處理時間分布，單位為毫秒。
時區為台北。小時欄為該時段起點，當前小時可能只涵蓋部分時間。無樣本時段省略。
只含目前帳號的統計。相同日期重複匯出的檔案會重疊，請勿直接相加。
資料含操作時段與使用量，分享前請依使用環境規範確認。

cache、shared、network 是共用資料服務成功取得資源的三種方式。
cross_tool 是其中跨工具重用的估計值，origin 為本次執行可追溯的先前工具。
forced 為其中要求重新取得的筆數。跨工具與強制更新都不可再加到總數中。
http 是院內傳輸送出次數，含重試與重新導向。attachment_http 是其中的快速附件請求。
http_429 與 http_4xx 分開計數。request_elapsed 為 send 呼叫耗時，可能包含後續重新導向。
interactive_wait 和 background_wait 依進入排程時的類型統計，detail 顯示取得名額時的優先層級。
first_ivi、first_va、first_oct 量到本機首次可讀取，未含網頁顯示。
每列的 le_* 欄為不累加的分箱，範圍為大於上一界、至此上界，第一箱含零，overflow 為超過末界。
合併多列時請加總各箱筆數，再找第 50 或 95 百分位所在箱。p50_upper_ms、p95_upper_ms 為上界估計。
"""

def _summary(row):
    n, total, maximum, *bins = row

    def upper(fraction):
        remaining = ceil(n * fraction)
        for edge, amount in zip(BOUNDS_MS, bins, strict=False):
            remaining -= amount
            if remaining <= 0:
                return min(edge, maximum / 1000)
        return maximum / 1000

    return {"n": n, "total_ms": total / 1000, "avg_ms": round(total / (n * 1000), 3),
            "max_ms": maximum / 1000, "p50_upper_ms": upper(.5), "p95_upper_ms": upper(.95)}


def _put(archive, name, data):
    # Constant filenames and ZIP timestamps. No source files or filesystem metadata.
    archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


def export(workspace, values):
    days = values.get("days") if isinstance(values, dict) else None
    if type(days) is not int or days not in (1, 7, DAYS) or set(values) != {"days"}:
        raise ValueError("請選擇今天、近 7 天或近 30 天。")
    history = workspace.gateway.performance.history
    first, last = window(days)
    rows = history.read(days)
    if not rows:
        raise ValueError("這段期間沒有可匯出的效能紀錄。")
    hours = sorted({key[0] for key in rows})
    totals, combined = Counter(), Hour()
    counts, times = io.StringIO(newline=""), io.StringIO(newline="")
    cw, tw = csv.writer(counts), csv.writer(times)
    common = ("hour", "version", "variant", "metric", "tool", "detail", "origin")
    cw.writerow((*common, "count"))
    tw.writerow((*common, "n", "total_ms", "avg_ms", "max_ms", "p50_upper_ms", "p95_upper_ms",
                 *(f"le_{n}" for n in BOUNDS_MS), "overflow"))
    for key, block in sorted(rows.items()):
        for dims, count in sorted(block.counts.items()):
            cw.writerow((*key, *dims, count))
            totals[dims[0]] += count
        for dims, row in sorted(block.timings.items()):
            tw.writerow((*key, *dims, *_summary(row).values(), *row[3:]))
            part = Hour()
            part.timings[dims[0]] = row
            combined.merge(part)
    policy = {"concurrent_accounts": workspace.root.gate.maximum}
    for name in ("min_delay_seconds", "max_delay_seconds", "max_attempts", "connect_timeout_seconds",
                 "read_timeout_seconds"):
        value = getattr(workspace.settings, name)
        if type(value) in (int, float) and 0 <= value <= 180:
            policy[name] = value
    summary = {"format": "vghks-performance-v1", "app_version": __version__, "variant": history.variant,
               "timezone": "Asia/Taipei", "days": days, "start_date": first[:10], "end_date": last[:10],
               "first_hour": hours[0], "last_hour": hours[-1], "hours_with_data": len(hours),
               "policy_at_export": policy, "counts": totals, "histogram_bounds_ms": BOUNDS_MS,
               "timings": {k: _summary(v) for k, v in combined.timings.items()}}
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        _put(archive, "summary.json", json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
        _put(archive, "counts.csv", counts.getvalue().encode("utf-8-sig"))
        _put(archive, "timings.csv", times.getvalue().encode("utf-8-sig"))
        _put(archive, "README.txt", GUIDE.encode("utf-8-sig"))
    return buffer.getvalue(), f"VGHKS-performance-{first[:10]}_{last[:10]}.zip"
