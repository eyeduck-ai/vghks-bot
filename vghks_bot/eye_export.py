"""One serial, resumable eye archive task in the account's normal read queue."""
from __future__ import annotations

import json
from collections import Counter, OrderedDict
from time import monotonic

from vghks_sdk.core.errors import error_info
from vghks_sdk.identifiers import normalize_mrn

from .analysis_fetch import ReadinessToken
from .analysis_store import digest, identifier
from .bot_store import fresh
from .connection_state import should_pause
from .eye_archive import archive, local_summary
from .eye_patient import PatientData, options
from .scanner import Cancelled, safe_failure
from .settings import timestamp
from .storage import ACTIVE, StorageError
from .tool_policy import CACHE

KIND = "eye_export"


class EyeExport:
    def __init__(self, app):
        self.app, self.review = app, app.review
        self.db, self.store = self.review.db, app.analysis.store

    def for_set(self, group):
        """Find a reusable cohort without loading every other set's handoff evidence."""
        expected = [m["mrn"] for m in group["members"]]
        with self.store.library.connect() as db:
            for row in db.execute("SELECT payload FROM analysis_cohorts WHERE "
                                  "json_extract(payload,'$.source_set')=? ORDER BY updated_at DESC",
                                  (group["id"],)):
                cohort = json.loads(row[0])
                if (all(m.get("account_id") == self.app.account_id for m in cohort["members"])
                        and [m["mrn"] for m in cohort["members"]] == expected):
                    return cohort
        return None

    def _scope(self, cohort_id):
        """Project only roster fields. Sets can carry very large SOAP handoff snapshots."""
        with self.store.library.read_snapshot() as db:
            cohort = db.execute("SELECT json_extract(payload,'$.source_set') FROM analysis_cohorts WHERE id=?",
                                (identifier(cohort_id),)).fetchone()
            if not cohort:
                raise ValueError("資料已刪除或不存在。")
            set_id = identifier(cohort[0])
            expected = [row[0] for row in db.execute(
                "SELECT json_extract(m.value,'$.mrn') FROM bot_documents d, json_each(d.payload,'$.members') m "
                "WHERE d.kind='set' AND d.id=? AND json_extract(d.payload,'$.account_id')=? ORDER BY m.key",
                (set_id, self.app.account_id))]
            rows = db.execute(
                "SELECT json_extract(m.value,'$.mrn') AS mrn, json_extract(m.value,'$.account_id') AS account_id, "
                "json_extract(m.value,'$.name') AS name, json_extract(m.value,'$.sex') AS sex, "
                "json_extract(m.value,'$.age') AS age, json_extract(m.value,'$.birthday') AS birthday, "
                "json_extract(m.value,'$.birthday_raw') AS birthday_raw "
                "FROM analysis_cohorts c, json_each(c.payload,'$.members') m WHERE c.id=? ORDER BY m.key",
                (cohort_id,)).fetchall()
        members = {row["mrn"]: dict(row) for row in rows}
        if (not members or len(members) != len(rows) or list(members) != expected
                or any(m["account_id"] != self.app.account_id or not isinstance(mrn, str)
                       or normalize_mrn(mrn) != mrn for mrn, m in members.items())):
            raise ValueError("病人集合或帳號已變更，請重新開啟清單。")
        return set_id, members

    @staticmethod
    def _stamp(db, task):
        return tuple(db.execute(
            "SELECT (SELECT updated_at FROM analysis_cohorts WHERE id=?), "
            "(SELECT updated_at FROM bot_documents WHERE kind='set' AND id=?)",
            (task["cohort_id"], task["set_id"])).fetchone())

    def cleared(self, task):
        if not task:
            return set()
        with self.store.library.connect() as db:
            rows = db.execute(
                "SELECT DISTINCT mrn FROM clinical_cache_deletions WHERE category!='registrations' "
                "AND deleted_at>=? AND mrn IN (SELECT value FROM json_each(?))",
                (task["created_at"], json.dumps([m["mrn"] for m in task["members"]])))
            return {row[0] for row in rows}

    def _task(self, key, cohort_id=None):
        task = self.db.get("task", identifier(key))
        if (task.get("kind") != KIND or task.get("account_id") != self.app.account_id
                or cohort_id and task.get("cohort_id") != cohort_id):
            raise ValueError("此項工作不屬於目前的眼科資料清單。")
        return task

    def source(self, values):
        with self.store.library.read_snapshot():
            cohort_id = values.get("cohort_id")
            if values.get("task_id"):
                task = self._task(values["task_id"], cohort_id)
                self.validate(task)
                cohort_id = task["cohort_id"]
            elif not cohort_id:
                cohort = self.for_set(self.db.get("set", identifier(values.get("set_id"))))
                if not cohort:
                    raise ValueError("此集合沒有已保存的分析清單。")
                cohort_id = cohort["id"]
            set_id, _ = self._scope(cohort_id)
            return {"id": cohort_id, "source_set": set_id}

    def _latest(self, cohort_id):
        tasks = self.db.documents("task", filters={"kind": KIND, "cohort_id": cohort_id}, limit=1)
        return tasks[0] if tasks else None

    def check_removal(self, *, set_id=None, cohort_id=None):
        """Called under the same workspace lock as task admission."""
        for task in self.db.task_summaries(kinds=[KIND], statuses=ACTIVE):
            if (set_id and task["set_id"] == set_id or cohort_id
                    and self._task(task["id"])["cohort_id"] == cohort_id):
                raise ValueError("請先暫停眼科資料打包並等待目前讀取結束，再移除病人或清單。")

    def validate(self, task):
        set_id, members = self._scope(task["cohort_id"])
        selected = [m["mrn"] for m in task["members"]]
        if (task.get("account_id") != self.app.account_id or task["set_id"] != set_id
                or not selected or len(set(selected)) != len(selected) or not set(selected) <= members.keys()):
            raise ValueError("原清單成員已變更，請重新開啟眼科資料打包。")
        return {key: members[key] for key in selected}

    @staticmethod
    def _check_roster(request, members):
        if "roster_revision" in request and request["roster_revision"] != digest(list(members)):
            raise ValueError("病人清單已變更，請重新確認人數及抓取範圍。")

    def existing(self, request, *, resume):
        if self.app.root.read_only or not self.app.gateway.online or not self.app.entered or self.app.closing:
            raise ValueError("請先使用可寫入的資料庫登入此帳號。")
        cohort_id = identifier(request.get("cohort_id"))
        requested = options(request)
        with self.store.library.read_snapshot():
            _, members = self._scope(cohort_id)
            self._check_roster(request, members)
            if resume and self.cleared(request):
                raise ValueError("本批資料曾經清除，請從眼科資料打包重新開始。")
            task = self._latest(cohort_id)
            if not task:
                return None
            if task.get("account_id") != self.app.account_id:
                raise ValueError("工作帳號不符。")
            if task["status"] in ACTIVE:
                if options(task) != requested:
                    raise ValueError("此清單正在抓取，請先暫停或等候完成，再變更抓取範圍。")
                return task["id"]
            if (not resume and request.get("auto") is True and options(task) == requested and not self.cleared(task)
                    and [m["mrn"] for m in task["members"]] == list(members)
                    and (task["status"] != "completed" or fresh(task["finished_at"], CACHE.today_seconds))):
                return task["id"]
        return None

    def prepare(self, task, values):
        with self.store.library.read_snapshot():
            cohort_id = identifier(values.get("cohort_id"))
            set_id, members = self._scope(cohort_id)
            self._check_roster(values, members)
            previous = self._latest(cohort_id)
        focus = values.get("focus_mrn", "")
        if not isinstance(focus, str) or focus and focus not in members:
            raise ValueError("指定病人不在此清單。")
        return {**task, "name": "眼科資料打包", "cohort_id": cohort_id, "set_id": set_id,
                "members": [{"mrn": mrn} for mrn in members], "focus_mrn": focus,
                "previous_task_id": previous["id"] if previous else "",
                "refresh": False, "force": False, **options(values)}

    def prioritize(self, values):
        with self.store.library.read_snapshot():
            task = self._task(values.get("task_id"), identifier(values.get("cohort_id")))
            mrn = values.get("mrn")
            if not isinstance(mrn, str) or mrn not in self.validate(task):
                raise ValueError("指定病人不在此工作清單。")
        with self.app.lock:
            state = self.app.states.get(task["id"])
            if state and task["status"] in ACTIVE:
                with state.lock:
                    state.eye_priority = mrn
        return {"ok": True}

    def context(self, values):
        """Resolve both the visible roster and an explicitly requested historical batch."""
        cohort_id = identifier(values.get("cohort_id"))
        set_id, members = self._scope(cohort_id)
        task = (self._task(values["task_id"], cohort_id) if values.get("task_id")
                else self._latest(cohort_id))
        if task:
            if task.get("account_id") != self.app.account_id or task.get("set_id") != set_id:
                raise ValueError("工作帳號不符。")
            selected = [m["mrn"] for m in task["members"]]
            if not selected or len(set(selected)) != len(selected) or not set(selected) <= members.keys():
                if values.get("task_id"):
                    raise ValueError("原清單成員已變更。")
                # A handoff removal invalidates the old task, not the ability
                # to read the remaining members' local data in offline mode.
                task = None
        return set_id, members, task

    def status(self, values):
        # Poll only the roster and compact per-person counters, never chart bodies.
        with self.store.library.read_snapshot():
            set_id, members, task = self.context(values)
            cleared = self.cleared(task)
            revision = digest([set_id, list(members), sorted(cleared), task and (task["id"], task["updated_at"],
                               task["revision"]), self.app.gateway.online])
            if values.get("revision") == revision:
                return {"unchanged": True}
            items = {row["mrn"]: row for row in self.db.items(task["id"])} if task else {}
            totals, issues, statuses = Counter(), Counter(), Counter()
            batch = [m["mrn"] for m in task["members"]] if task else list(members)
            for mrn in batch:
                item = items.get(mrn, {})
                if mrn in cleared:
                    item = {"status": "partial", "issues": [{"part": "patient", "code": "CLEARED"}]}
                if not item.get("processing"):
                    statuses[item.get("status")] += 1
                totals.update(item.get("counts", {}))
                issues.update((x["part"], x["code"]) for x in item.get("issues", []))
            stats = {k: statuses[k] for k in ("ready", "partial", "forbidden", "error")}
            stats.update(total=len(batch), done=sum(stats.values()), counts=dict(totals),
                         issues=[{"part": k, "code": c, "count": v} for (k, c), v in sorted(issues.items())])
            header = ({**{key: task[key] for key in ("id", "message", "status", "progress")},
                       **options(task)} if task else None)
            return {"task": header, "options": options(task or {}), "stats": stats,
                    "order_breakdown": bool(task and "order_oct_text" in task),
                    "revision": revision, "cleared": bool(cleared),
                    "online": self.app.gateway.online, "read_only": self.app.root.read_only,
                    "roster_revision": digest(list(members)), "roster_count": len(members),
                    "changed": list(members) != batch}

    def execute(self, state, task):
        # A generator is suspended only between complete resources. All patients
        # run on the one AccountQueue thread under its gateway.task_context.
        with self.store.library.read_snapshot() as db:
            members = self.validate(task)
            stamp = self._stamp(db, task)
        pending = OrderedDict.fromkeys(members)
        readiness = ReadinessToken()
        focus = task.get("focus_mrn")
        active = ""
        while pending:
            state.check_cancel()
            with state.lock:
                focus = getattr(state, "eye_priority", "") or focus
                state.eye_priority = ""
            if focus in pending:
                pending.move_to_end(focus, last=False)
            focus = ""
            mrn = next(iter(pending))
            if active != mrn:
                # All membership removals also take the admission lock. Only
                # re-project the entire list when either document has changed.
                with self.store.library.read_snapshot() as db:
                    if stamp != self._stamp(db, task):
                        members = self.validate(task)
                        stamp = self._stamp(db, task)
                active = mrn
                if pending[mrn] is None:
                    pending[mrn] = self._patient(state, task, members[mrn], readiness)
            if next(pending[mrn], None) is None:
                del pending[mrn]

    def _patient(self, state, task, member, readiness):
        key, mrn = task["id"], member["mrn"]
        previous = self.db.item(key, mrn) or {}
        if previous.get("status") == "ready" and not previous.get("processing"):
            return  # A resume only visits pending or incomplete patients.
        if not previous and task.get("previous_task_id"):
            prior = self.db.item(task["previous_task_id"], mrn) or {}
            if not self.app.library_data.cleared(mrn, category="soap", since=prior.get("checked_at", "")):
                previous = {"empty_soap": prior.get("empty_soap", {})}
        data = PatientData(self.app, member, options(task), previous)
        last = 0.0

        def publish(stage, *, done=False):
            nonlocal last
            state.check_cancel()
            now = monotonic()
            if not done and now - last < .35:
                return
            last = now
            row = data.summary()
            row.update(stage=stage, processing=not done, checked_at=timestamp())
            if not done:
                row["status"] = "running"
            with self.store.library.batch():
                self.db.item(key, mrn, row)
                self.review.report(state, task, stage=stage)

        try:
            for stage in data.collect(readiness, state.check_cancel):
                publish(stage)
                yield True
        except (Cancelled, StorageError):
            raise
        except Exception as exc:
            if should_pause(exc) or not self.app.gateway.online:
                raise
            status = "forbidden" if error_info(exc).category == "AUTHORIZATION" else "error"
            data.fail(status, safe_failure(exc)[1])
        publish({"ready": "已完成", "partial": "部分完成", "forbidden": "未取得調閱權限",
                 "error": "未完成"}[data.status], done=True)

    def download(self, values):
        return archive(self, values)

    def local(self, values):
        return local_summary(self, values)
