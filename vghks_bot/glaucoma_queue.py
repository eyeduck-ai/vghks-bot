"""Glaucoma prefetch policy and account-scoped, local-only progress."""
from __future__ import annotations

import json

from .analysis_store import digest
from .bot_store import fresh
from .cataract_queue import EyeAnalysisQueue
from .glaucoma_manual import DOCUMENT
from .retina_case import default_period
from .storage import ACTIVE
from .tool_policy import CACHE, checked_today, covers_period


class GlaucomaQueue(EyeAnalysisQueue):
    module = "glaucoma"

    def period(self):
        return default_period()

    def online(self):
        return bool(getattr(self.app, "entered", False) and self.app.gateway.online
                    and not self.app.offline_mode and not self.app.root.read_only)

    def handle(self, values):
        if values.get("action") != "refresh":
            result = super().handle(values)
            if values.get("action") in ("pause", "resume"):
                self.app.glaucoma_capture.batch_pause(values["cohort_id"], result["state"] == "paused")
            return result
        if not self.online():
            raise ValueError("請先登入可編輯的帳號。")
        # A one-patient manual update is a normal account job and does not
        # resume a paused batch, or change its dates for other patients.
        return self.analysis.start({"cohort_id": values.get("cohort_id"), "modules": [self.module],
                                    "mrn": values.get("mrn"), "refresh": True,
                                    "start": values.get("start", ""), "end": values.get("end", "")})

    def check_removal(self, cohort_id, mrns):
        if ((self.cohort_id == cohort_id and self.active in mrns)
                or any(run["options"]["modules"] == [self.module] and run["options"].get("mrn") in mrns
                       and run["status"] in ACTIVE for run in self.analysis.store.run_summaries(cohort_id))):
            raise ValueError("此病人正在抓取，請待本次讀取結束再移除。")

    def remove_members(self, cohort_id, mrns, callback):
        def update():
            with self.app.lock:
                self.check_removal(cohort_id, mrns)
                return callback()
        return super().remove_members(cohort_id, mrns, update)

    def status(self, values):
        cohort_id, selected = values.get("cohort_id"), values.get("mrn")
        queue = self.snapshot(cohort_id)
        store = self.analysis.store
        period = self.period()
        # Read the worker state before the DB snapshot. If it has finished,
        # this snapshot must include its final write even when offline.
        captures = self.app.glaucoma_capture.states(cohort_id)
        with store.library.read_snapshot() as db:
            cohort = store.document("analysis_cohorts", cohort_id)
            members = {member["mrn"]: member for member in cohort["members"]
                       if member.get("account_id") == self.app.account_id}
            if selected is not None and (not isinstance(selected, str) or selected not in members):
                raise ValueError("病人不在此帳號的分析清單。")
            queue["pending"] = [mrn for mrn in queue["pending"] if mrn in members]
            for key in ("active_mrn", "priority_mrn"):
                if queue.get(key) not in members:
                    queue[key] = ""
            if selected:
                members = {selected: members[selected]}
            # Poll only indexed timestamps and small scope markers. Do not
            # deserialize a cohort's report manifests, images or SOAP bodies.
            packed = (json.dumps(list(members)),)
            markers = {row["mrn"]: (json.loads(row["payload"]), row["saved_at"]) for row in db.execute(
                "SELECT mrn,payload,saved_at FROM analysis_step_metadata WHERE key='glaucoma-coverage' "
                "AND mrn IN (SELECT value FROM json_each(?))", packed)}
            deletions = dict(db.execute("SELECT mrn,MAX(deleted_at) FROM clinical_cache_deletions "
                                        "WHERE category IN ('analysis','orders','numeric','visits','soap') "
                                        "AND mrn IN (SELECT value FROM json_each(?)) GROUP BY mrn", packed))
            revisions = {mrn: [] for mrn in members}
            for mrn, saved in db.execute("SELECT id,updated_at FROM bot_documents WHERE kind=? "
                                         "AND id IN (SELECT value FROM json_each(?))", (DOCUMENT, *packed)):
                revisions[mrn].append((DOCUMENT, saved))
            for table, field in (("analysis_step_metadata", "saved_at"), ("records", "updated_at")):
                for mrn, count, saved in db.execute(
                        f"SELECT mrn,COUNT(*),MAX({field}) FROM {table} "
                        "WHERE mrn IN (SELECT value FROM json_each(?)) GROUP BY mrn", packed):
                    revisions[mrn].append((table, count, saved))
            latest, active = {}, {}
            for run in store.run_summaries(cohort_id):
                mrn = run["options"].get("mrn")
                if run["options"]["modules"] != [self.module] or mrn not in members:
                    continue
                latest.setdefault(mrn, run["status"])
                if run["status"] in ACTIVE:
                    active.setdefault(mrn, run["id"])
            rows, pending = [], set(queue["pending"])
            for mrn, member in members.items():
                coverage, saved = markers.get(mrn, ({}, ""))
                cleared = mrn in deletions and deletions[mrn] >= saved
                # A completed chart covers today's automatic intake. A partial
                # read only gets the short delay before another attempt.
                covered = not cleared and checked_today(saved) and covers_period(coverage, period)
                ready = covered and coverage["complete"]
                status = latest.get(mrn, "idle")
                # The newest saved chart can come from another cohort. Keep
                # its partial result visible even during the no-refetch window.
                if not cleared and coverage and status in {"idle", "partial", "completed"}:
                    status = "completed" if coverage["complete"] else "partial"
                if mrn in active or queue["active_mrn"] == mrn:
                    status = "running"
                elif mrn in pending:
                    status = "paused" if queue["state"] == "paused" else "queued"
                rows.append({**{key: member.get(key, "") for key in ("mrn", "name", "age", "birthday", "sex")},
                             "capture": captures.get(mrn, "idle"),
                             "ready": ready and mrn not in active,
                             "attempted": cleared or ready or (covered and fresh(saved, CACHE.today_seconds)),
                             "cache_cleared": cleared, "active_run_id": active.get(mrn, ""),
                             "status": status, "data_revision": digest([revisions[mrn], deletions.get(mrn)])})
        return {"members": rows, "ready": all(row["ready"] for row in rows),
                "online": self.online(), "queue": queue}
