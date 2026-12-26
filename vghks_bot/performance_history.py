"""Per-account hourly aggregates. No event log, identifiers, request strings or free-form tags."""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from bisect import bisect_left
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

from . import __version__
from .settings import TAIPEI
from .tool_policy import OWNER, TOOLS

DAYS = 30
# Noncumulative milliseconds. Keep the final overflow bin, never average percentiles.
BOUNDS_MS = (1, 2, 5, 10, 20, 50, 100, 200, 300, 500, 750, 1000, 1500, 2000, 3000,
             5000, 10000, 15000, 30000, 60000, 120000, 300000)
_BOUNDS_US = tuple(ms * 1000 for ms in BOUNDS_MS)
TOOLS_ALLOWED = frozenset({*TOOLS, "direct", "system", "other"})
PRIORITIES = ("interactive", "focused", "background", "idle")
RESOURCES = frozenset({"visits", "soap", "numeric_history", "case_numeric", "scan_asset", "orders-case",
                       "orders-history", "orders-recent", "get_order_detail", "get_order_report", "get_pacs_study",
                       "download_pdf", "download_pacs_image", "pdf", "surgery_index"})
DETAILS = frozenset({*RESOURCES, *PRIORITIES, "other", "all", "attachment", "normal"})
COUNTERS = frozenset({"network", "cache", "shared", "cross_tool", "joined_wait", "join_bypass", "forced",
                      "acquisition_error", "inference_hits", "repairs", "http", "attachment_http",
                      "http_2xx", "http_3xx", "http_4xx", "http_429", "http_5xx", "http_other",
                      "http_exception", "queue_timeout", "deferred"})
TIMINGS = frozenset({"interactive_wait", "background_wait", "snapshot", "transaction", "retina_read",
                     "retina_write", "first_oct", "first_va", "first_ivi", "retina_ocr", "retina_features",
                     "biometry", "glaucoma_ocr", "request_elapsed"})
_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, RecursionError)
_TABLE = "performance_hours_v1"


def owner(kind):
    if kind == "clinical_repair":
        return "retina"
    if kind == "retina_review_idle":
        return "approvals"
    return OWNER.get(kind, "direct" if not kind else "other")


def resource_kind(resource):
    if not isinstance(resource, tuple) or not resource or not isinstance(resource[0], str):
        return "other"
    key = resource[0].split(":", 1)[0]
    if key == "branch" and len(resource) > 1:
        key = resource[1]
    return key if isinstance(key, str) and key in RESOURCES else "other"


def now():
    return datetime.now(TAIPEI)


def window(days):
    end = now().date()
    return (end - timedelta(days=days - 1)).isoformat() + "T00", end.isoformat() + "T23"


def valid_hour(value):
    return (isinstance(value, str) and bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}", value))
            and datetime.fromisoformat(value).isoformat(timespec="hours") == value)


def _valid_key(key):
    return (len(key) == 4 and all(type(x) is str for x in key) and key[1] in TOOLS_ALLOWED
            and key[2] in DETAILS and (not key[3] or key[3] in TOOLS_ALLOWED))


class Hour:
    def __init__(self):
        self.counts = Counter()
        self.timings = {}

    def observe(self, key, seconds):
        us = min(86_400_000_000, max(0, round(seconds * 1_000_000)))
        row = self.timings.setdefault(key, [0] * (len(BOUNDS_MS) + 4))
        row[0] += 1
        row[1] += us
        row[2] = max(row[2], us)
        row[3 + bisect_left(_BOUNDS_US, us)] += 1

    def merge(self, other):
        self.counts.update(other.counts)
        for key, new in other.timings.items():
            old = self.timings.get(key)
            if old is None:
                self.timings[key] = new.copy()
            else:
                values = [a + b for a, b in zip(old, new, strict=True)]
                values[2] = max(old[2], new[2])
                self.timings[key] = values

    def encode(self):
        return json.dumps([[*key, value] for group in (self.counts, self.timings)
                           for key, value in group.items()], separators=(",", ":"))

    @classmethod
    def decode(cls, raw):
        # Portable databases are external input. Reconstruct only known keys and integer cells.
        if type(raw) is not str or len(raw) > 2_000_000:
            raise ValueError("invalid performance record")
        result = cls()
        for record in json.loads(raw):
            if type(record) is not list or len(record) != 5 or not _valid_key(record[:4]):
                raise ValueError("invalid performance dimension")
            key, value = tuple(record[:4]), record[4]
            if key[0] in COUNTERS and type(value) is int and 0 <= value < 2**53:
                result.counts[key] = value
            elif (key[0] in TIMINGS and type(value) is list and len(value) == len(BOUNDS_MS) + 4
                  and all(type(x) is int and 0 <= x < 2**63 for x in value)
                  and value[0] and value[0] == sum(value[3:]) and value[2] <= 86_400_000_000
                  and value[2] <= value[1] <= value[0] * value[2]):
                result.timings[key] = value
            else:
                raise ValueError("invalid performance cell")
        return result


class History:
    """The account's existing scheduler flushes deltas. No I/O on a clinical request's hot path."""

    def __init__(self, path, variant, *, readonly=False):
        self.path, self.variant, self.readonly = path, variant, readonly
        self._io = threading.Lock()
        self._lock = threading.Lock()
        self._pending = {}
        self.unsaved = False

    def record(self, name, value, tool, detail, origin=""):
        key = (name, tool, detail, origin)
        if self.readonly or not _valid_key(key):
            return
        stamp = now().isoformat(timespec="hours")[:13]
        with self._lock:
            if len(self._pending) >= DAYS * 24 and stamp not in self._pending:
                del self._pending[min(self._pending)]
            if name in COUNTERS and type(value) is int and 0 <= value < 2**53:
                self._pending.setdefault(stamp, Hour()).counts[key] += value
            elif name in TIMINGS and math.isfinite(value):
                self._pending.setdefault(stamp, Hour()).observe(key, value)

    @contextmanager
    def _db(self, write=False):
        uri = self.path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db, db:
            # Use the same SQLite schema settings as Library. The packaged
            # SQLite uses json_extract() in the clinical expression indexes.
            yield db

    def _save(self, db, delta):
        first, last = window(DAYS)
        db.execute("BEGIN IMMEDIATE")
        db.execute(f"""CREATE TABLE IF NOT EXISTS {_TABLE}(
            hour TEXT,version TEXT,variant TEXT,stats TEXT NOT NULL,
            PRIMARY KEY(hour,version,variant)) WITHOUT ROWID""")
        db.execute(f"DELETE FROM {_TABLE} WHERE hour<?", (first,))
        for stamp, additions in delta.items():
            if not first <= stamp <= last:
                continue
            key = (stamp, __version__, self.variant)
            old = db.execute(f"SELECT stats FROM {_TABLE} WHERE hour=? AND version=? AND variant=?", key).fetchone()
            row = Hour.decode(old[0]) if old else Hour()
            row.merge(additions)
            db.execute(f"INSERT OR REPLACE INTO {_TABLE} VALUES(?,?,?,?)", (*key, row.encode()))

    def include_pending(self, destination):
        """Apply unsaved deltas to the staged copy only, without consuming them."""
        with self._io, self._lock:
            if not self.readonly and self._pending:
                try:
                    with destination:
                        self._save(destination, self._pending)
                except _ERRORS:
                    # An incompatible diagnostics table must not prevent a clinical backup.
                    self.unsaved = True

    def flush(self):
        if self.readonly:
            return
        with self._io:
            with self._lock:
                if not self._pending:
                    return
                delta, self._pending = self._pending, {}
            try:
                with self._db(write=True) as db:
                    self._save(db, delta)
                self.unsaved = False
            except _ERRORS:
                # Preserve unsaved counts and retry without interfering with clinical jobs.
                self.unsaved = True
                with self._lock:
                    for stamp, additions in delta.items():
                        self._pending.setdefault(stamp, Hour()).merge(additions)

    def _read(self, days, *, metadata=False):
        first, last = window(days)
        rows = {}
        with self._io:
            with self._db() as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone():
                    fields = "hour,version,variant" if metadata else "hour,version,variant,stats"
                    for record in db.execute(f"SELECT {fields} FROM {_TABLE} WHERE hour BETWEEN ? AND ?", (first, last)):
                        hour, version, variant = key = record[:3]
                        if (not valid_hour(hour) or type(version) is not str
                                or not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", version)
                                or variant not in {"lite", "full", "basic", "source"}):
                            raise ValueError("invalid performance interval")
                        rows[key] = None if metadata else Hour.decode(record[3])
            with self._lock:
                for hour, block in self._pending.items():
                    if first <= hour <= last:
                        key = (hour, __version__, self.variant)
                        if metadata:
                            rows[key] = None
                        else:
                            rows.setdefault(key, Hour()).merge(block)
        return rows

    def info(self):
        try:
            hours = sorted({k[0] for k in self._read(DAYS, metadata=True)})
            return {"first": hours[0] if hours else "", "last": hours[-1] if hours else "", "hours": len(hours),
                    "unsaved": self.unsaved, "readonly": self.readonly, "days": DAYS}
        except _ERRORS:
            return {"unavailable": True}

    def read(self, days):
        try:
            return self._read(days)
        except _ERRORS:
            raise ValueError("效能歷史無法讀取，請確認資料庫可用並重試。") from None
