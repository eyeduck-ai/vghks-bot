"""Progress, cancellation and explicit access review for one IVI session."""
from __future__ import annotations

import copy
import secrets
import threading

COUNTS = ("visits", "soap", "numeric", "orders", "images", "pdfs", "surgeries", "reviews", "issues")


class Stopped(Exception):
    pass


def _initial(mrns):
    counts = dict.fromkeys(COUNTS, 0)
    return {"requests": 0, "cached": 0,
            "patients": [{"mrn": mrn, "status": "等待中", **counts} for mrn in mrns]}


class Job:
    def __init__(self, folder, mrns, *, gateway=None):
        self.folder, self.mrns = folder, tuple(mrns)
        self.gateway = gateway
        self.yielding = threading.Event()
        self.cv = threading.Condition()
        self.state = _initial(self.mrns)
        self.stopping = threading.Event()
        self.current = None
        self.repair = False
        self.reason = None
        self.before_read = None

    def begin_patient(self, mrn):
        """Reuse the integrated connection, never a prior patient's access decision."""
        with self.cv:
            self.checkpoint()
            self.current = None
            self.reason = None
            self.mrns = (mrn,)
            self.state = _initial(self.mrns)

    def action(self, action, data):
        with self.cv:
            if action == "state":
                return copy.deepcopy(self.state)
            if action == "exit":
                self.stopping.set()
                self.cv.notify_all()
                return {}
            if action == "access" and "access" in self.state and not self.stopping.is_set():
                prompt = self.state["access"]
                allowed = {o["code"] for o in prompt["options"] if o["label"]} | {""}
                code = data.get("code")
                if data.get("id") != prompt["id"] or not isinstance(code, str) or code not in allowed:
                    raise ValueError("調閱確認已失效或選項無效。")
                self.reason = code
                self.state.pop("access")
                self.cv.notify_all()
            else:
                raise ValueError("目前無法執行這個操作。")
            return copy.deepcopy(self.state)

    def checkpoint(self):
        if self.stopping.is_set():
            raise Stopped()

    def sleep(self, seconds):
        self.checkpoint()
        self.stopping.wait(seconds)
        self.checkpoint()

    def increment(self, name):
        with self.cv:
            self.state[name] += 1

    def update(self, slot, **changes):
        with self.cv:
            self.state["patients"][slot - 1].update(changes)

    def counts(self, slot):
        with self.cv:
            return {k: self.state["patients"][slot - 1][k] for k in COUNTS}

    def access(self, mrn, options):
        if self.repair:
            return ""
        with self.cv:
            self.checkpoint()
            if mrn != self.current or mrn not in self.mrns:
                return ""
            self.reason = None
            self.state["access"] = {"id": secrets.token_hex(16), "mrn": mrn, "options": options}
            self.cv.notify_all()
            prompt = getattr(self.gateway, "pending_access", None)
            if prompt:
                prompt.set()
            try:
                self.cv.wait_for(lambda: self.stopping.is_set() or self.reason is not None)
            finally:
                self.state.pop("access", None)
                if prompt:
                    prompt.clear()
            self.checkpoint()
            return self.reason
