"""Account-local task admission and bounded foreground execution."""
from __future__ import annotations

import hashlib
import json
import threading
from collections import deque
from contextlib import contextmanager
from queue import Queue

from .tool_policy import FAMILIES


def bot_task_kind(task):
    """Keep the existing resolve results but schedule a pasted list with its tool."""
    kind = task.get("kind", "")
    return "eye_resolve" if kind == "resolve" and task.get("batch_tool") == "eyeExport" else kind


def task_kind(job):
    """Use the same task name for account dispatch and network admission."""
    if job is None:
        return ""  # shutdown sentinel
    state, _, source = job
    if source is None:
        return "scan"
    if source.get("sheet_sync"):
        return "sheet_sync"
    if source.get("bot_task"):
        return bot_task_kind(source["bot_task"])
    if source.get("analysis"):
        return "glaucoma" if source["analysis"].get("options", {}).get("modules") == ["glaucoma"] else "analysis"
    if source.get("workflow"):
        return state.data.get("kind", "")
    return "reclassify"


class AccountQueue(Queue):
    """Overlap independent read workflows, never their actual SDK calls."""

    # Jobs sharing mutable results must finish in order. Anything not listed,
    # including sheet writes and shutdown, is an exclusive barrier.
    FAMILY = FAMILIES
    MAX_BYPASSES = 3

    def __init__(self, focused_kinds=frozenset):
        super().__init__()
        self.focused_kinds = focused_kinds
        self._bypasses = 0
        self._running_kind = ""
        self.running = set()

    def _next_index(self, focused):
        if self._bypasses >= self.MAX_BYPASSES:
            return 0
        if focused:
            for index, job in enumerate(self.queue):
                kind = task_kind(job)
                if kind not in self.FAMILY:
                    break  # never cross sheet writes, reclassification or unknown jobs
                if kind in focused:
                    return index
        return 0

    def _get(self, index=None):
        # Queue.get holds its mutex. One focus snapshot preserves FIFO within
        # a tool even if the user changes tabs while we pick the next job.
        if index is None:
            index = self._next_index(self.focused_kinds())
        self._bypasses = self._bypasses + 1 if index else 0
        job = self.queue[index]
        del self.queue[index]
        self._running_kind = task_kind(job)
        return job

    def take(self):
        # Normally dispatch one workflow. If another independent tool gets
        # focus, admit one additional reader so its next SDK operation can
        # compete at the shared gate before a long batch finishes.
        with self.not_empty:
            while True:
                if not self.queue or len(self.running) >= 2:
                    self.not_empty.wait()
                    continue
                focused = self.focused_kinds()
                index = self._next_index(focused)
                kind = task_kind(self.queue[index])
                if self.running:
                    family = self.FAMILY.get(kind)
                    if (kind not in focused or not family or
                            any(self.FAMILY.get(k) in {None, family} for k in self.running)):
                        self.not_empty.wait(.2)
                        continue
                job = self._get(index)
                if job is not None:
                    self.running.add(kind)
                self.not_full.notify()
                return job

    def finish(self, kind):
        with self.not_empty:
            self.running.remove(kind)
            self.not_empty.notify_all()
        self.task_done()

    def blocks_prefetch(self, kind, compatible):
        """Allow focused prefetch to compete at the network gate with unrelated reads."""
        with self.mutex:
            if not self.unfinished_tasks:
                return False
            if kind not in self.focused_kinds():
                return True
            if self.running:
                return not self.running <= compatible or any(task_kind(job) not in compatible for job in self.queue)
            if self.unfinished_tasks > len(self.queue) and self._running_kind not in compatible:
                return True
            return any(task_kind(job) not in compatible for job in self.queue)


def request_key(values):
    normalized = {**values, "kind": values.get("kind", "review"), "force": values.get("force") is True,
                  "refresh": values.get("refresh") is True}
    if normalized["kind"] == "resolve":
        normalized.setdefault("identifier_kind", "mrn")
    if isinstance(normalized.get("identifiers"), str):
        normalized["identifiers"] = normalized["identifiers"].split()
    return hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class TaskManager:
    def __init__(self, queue, *, foreground_limit=4, pending_limit=64):
        self.queue = queue
        self.foreground_limit, self.pending_limit = foreground_limit, pending_limit
        self.lock = threading.RLock()
        self.active = set()
        self.pending = deque()
        self.requests = {}

    @contextmanager
    def admission(self, count=1, *, foreground=False):
        from .jobs import BusyError

        with self.lock:
            waiting = count
            if foreground:
                waiting -= min(count, self.foreground_limit - len(self.active))
            if self.queue.qsize() + len(self.pending) + waiting > self.pending_limit:
                raise BusyError("此帳號的待執行任務已額滿，請等待完成或暫停後再試。")
            yield

    def existing(self, key):
        with self.lock:
            return self.requests.get(key)

    def submit(self, task_id, key, launch, cancel):
        with self.lock:
            self.requests[key] = task_id
            if len(self.active) < self.foreground_limit:
                self.active.add(task_id)
                launch()
            else:
                self.pending.append((task_id, launch, cancel))

    def complete(self, task_id):
        with self.lock:
            self.active.discard(task_id)
            self.requests = {key: value for key, value in self.requests.items() if value != task_id}
            while self.pending and len(self.active) < self.foreground_limit:
                key, launch, _ = self.pending.popleft()
                self.active.add(key)
                launch()

    def cancel(self, task_id):
        callback = None
        with self.lock:
            for item in self.pending:
                if item[0] == task_id:
                    self.pending.remove(item)
                    callback = item[2]
                    self.requests = {key: value for key, value in self.requests.items() if value != task_id}
                    break
        if callback:
            callback()
        return bool(callback)

    def cancel_pending(self):
        with self.lock:
            ids = [item[0] for item in self.pending]
        for key in ids:
            self.cancel(key)

    def remove_queued(self, task_id):
        # Queue owns its mutex; no running job can be removed by this path.
        with self.queue.mutex:
            job = next((job for job in self.queue.queue if job is not None and job[0].data["id"] == task_id), None)
            if job is None:
                return None
            self.queue.queue.remove(job)
            self.queue.unfinished_tasks -= 1
            if not self.queue.unfinished_tasks:
                self.queue.all_tasks_done.notify_all()
            self.queue.not_full.notify_all()
            return job
