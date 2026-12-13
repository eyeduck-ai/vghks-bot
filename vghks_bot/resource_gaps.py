"""Bounded background repairs. A persisted gap is never an authorization to fetch."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from vghks_sdk.core.errors import SDKError, error_info

from .connection_state import should_pause


def retryable(exc):
    """Only replay a safe, transient read after the SDK's own handling."""
    if not isinstance(exc, SDKError) or should_pause(exc):
        return False
    info = error_info(exc)
    markers = f"{info.phase} {info.code}".upper()
    if any(part in markers for part in ("AUTH", "LOGIN", "ACCESS", "PASSWORD", "PERMISSION")):
        return False
    if info.category not in {"HTTP", "NETWORK"} or info.retry_safe is False:
        return False
    if info.http_status and info.http_status not in (408, 425, 429, 500, 502, 503, 504):
        return False
    return bool(info.retry_recommended or (info.retry_safe and info.http_status in (408, 425)))


# Delay in seconds after the initial miss, then after each attempted repair.
BACKOFF = (90, 300, 1800)


@dataclass
class GapReport:
    attempted: set = field(default_factory=set)
    failed: dict = field(default_factory=dict)
    blocked: set = field(default_factory=set)

    def block(self, kind, item):
        key = (kind, item)
        self.blocked.add(key)
        self.failed.pop(key, None)
        self.attempted.discard(key)

    def note(self, kind, item, target=None):
        key = (kind, item)
        if target and key in self.blocked:
            return
        self.blocked.discard(key)
        self.attempted.add(key)
        if target:
            self.failed[key] = target
        else:
            self.failed.pop(key, None)


class GapLedger:
    """Store opaque resource identifiers and scope, never an SDK object or a login."""

    def __init__(self, library, tool):
        self.library, self.tool = library, tool

    @staticmethod
    def _exists(db):
        return db is not None and db.execute("PRAGMA table_info(resource_gaps)").fetchone()

    def commit(self, mrn, report):
        if not report.attempted and not report.blocked:
            return
        if not report.failed:
            with self.library.db() as db:
                if not self._exists(db) or not db.execute(
                        "SELECT 1 FROM resource_gaps WHERE tool=? AND mrn=? LIMIT 1", (self.tool, mrn)).fetchone():
                    return
        with self.library.db(write=True) as db:
            params = (self.tool, mrn)
            rows = db.execute("SELECT kind,item FROM resource_gaps WHERE tool=? AND mrn=?", params)
            completed = (set(rows) & report.attempted) - report.failed.keys()
            db.executemany("UPDATE resource_gaps SET due=0 WHERE tool=? AND mrn=? AND kind=? AND item=?",
                           [(*params, *key) for key in report.blocked])
            db.executemany("DELETE FROM resource_gaps WHERE tool=? AND mrn=? AND kind=? AND item=?",
                           [(*params, *key) for key in completed])
            db.executemany("""INSERT INTO resource_gaps VALUES(?,?,?,?,?,0,?)
                ON CONFLICT(tool,mrn,kind,item) DO UPDATE SET target=excluded.target""",
                [(*params, *key, json.dumps(value), time.time() + BACKOFF[0]) for key, value in report.failed.items()])
        if completed and self.library.performance:
            self.library.performance.count("repairs", len(completed), tool=self.tool)

    def earliest(self, patients):
        if not patients:
            return None
        with self.library.db() as db:
            if not self._exists(db):
                return None
            return db.execute("""SELECT mrn,min(due) FROM resource_gaps WHERE tool=? AND due>0 AND
                    mrn IN (SELECT value FROM json_each(?)) GROUP BY mrn ORDER BY min(due),mrn LIMIT 1""",
                    (self.tool, json.dumps(list(patients)))).fetchone()

    def claim(self, mrn):
        """Advance the deadline before any I/O, including interrupted runs."""
        now = time.time()
        with self.library.db(write=True) as db:
            keys = (self.tool, mrn)
            rows = db.execute("""SELECT kind,item,target,attempts FROM resource_gaps
                WHERE tool=? AND mrn=? AND due>0 AND due<=? ORDER BY due LIMIT 24""", (*keys, now)).fetchall()
            db.executemany("""UPDATE resource_gaps SET attempts=attempts+1,due=?
                WHERE tool=? AND mrn=? AND kind=? AND item=?""",
                [(now + BACKOFF[n+1] if n+1 < len(BACKOFF) else 0, *keys, kind, item)
                 for kind, item, _, n in rows])
        return {(kind, item): json.loads(payload) for kind, item, payload, _ in rows}

    def suspend(self, mrn):
        with self.library.db(write=True) as db:
            db.execute("UPDATE resource_gaps SET due=0 WHERE tool=? AND mrn=?", (self.tool, mrn))
