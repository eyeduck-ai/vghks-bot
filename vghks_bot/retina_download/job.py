"""Single-owner worker. Only the standalone glaucoma tool accepts a local roster."""
from __future__ import annotations

import copy
import re
import secrets
import sqlite3
import threading
import unicodedata
from zipfile import BadZipFile

from vghks_sdk import PortalCredentials
from vghks_sdk.core.errors import SDKError, error_info

from ..connection_state import failure_message
from ..settings import credentials
from . import archive
from .collect import NoVerifiedPatients, collect
from .portal import connect

COUNTS = ("visits", "soap", "numeric", "orders", "images", "pdfs", "surgeries", "reviews", "issues")
GLAUCOMA_COUNTS = tuple(key for key in COUNTS if key != "reviews")


class Stopped(Exception):
    pass


def glaucoma_roster(raw):
    if not isinstance(raw, str) or len(raw) > 1024:
        raise ValueError("請核對病歷號名單。")
    rows = tuple(re.split(r"[\s,、;]+", unicodedata.normalize("NFKC", raw).strip()))
    if not archive.valid_glaucoma_roster(rows):
        raise ValueError("請輸入 1 至 20 個不同的病歷號，每個限 1 至 12 位數字。")
    return rows


def _initial(mrns, folder, demo, glaucoma=False):
    editable = glaucoma and not demo
    counts = dict.fromkeys(GLAUCOMA_COUNTS if glaucoma else COUNTS, 0)
    message = ("請先輸入本次獲授權調閱的病歷號，再核對名單。" if not mrns else
               "已確認名單。登入後依序掃描所有可見的眼科門診。")
    return {"phase": "idle", "requests": 0, "cached": 0, "issues": 0, "options": [],
            "demo": demo, "folder": str(folder), "output": "",
            "glaucoma": glaucoma, "editable": editable,
            "message": message if glaucoma else "僅供院內授權使用。僅查詢本次指定的四位病人，不必輸入病歷號。",
            "patients": [{"mrn": mrn, "status": "等待中", "problems": [], **counts}
                         for mrn in mrns]}


class Job:
    def __init__(self, folder, mrns, *, demo=False, connector=connect, gateway=None, glaucoma=False):
        self.folder, self.mrns, self.demo = folder, tuple(mrns), demo
        self.glaucoma = glaucoma
        if glaucoma and not demo and self.mrns:
            self.mrns = glaucoma_roster("\n".join(self.mrns))
        self.gateway = gateway
        self.yielding = threading.Event()
        self.connector = connector
        self.cv = threading.Condition()
        self.state = _initial(self.mrns, folder, demo, glaucoma)
        self.stopping = threading.Event()
        self.thread = None
        self.current = None
        self.result = None
        self.choice = None
        self.reason = None
        self.before_read = None

    def begin_patient(self, mrn):
        """Reuse the integrated connection, never a prior patient's access decision."""
        with self.cv:
            self.checkpoint()
            self.current = None
            self.reason = None
            self.mrns = (mrn,)
            self.state = _initial(self.mrns, self.folder, self.demo, self.glaucoma)

    def _phase(self, phase, message):
        self.state.update(phase=phase, message=message)
        self.cv.notify_all()

    def _spawn(self, target, *args):
        self.thread = threading.Thread(target=target, args=args, daemon=True, name="retina-worker")
        self.thread.start()

    def action(self, action, data):
        with self.cv:
            phase = self.state["phase"]
            if action == "state":
                return copy.deepcopy(self.state)
            if action == "exit":
                self.stopping.set()
                self.cv.notify_all()
                return {}
            if action == "roster" and phase == "idle" and self.glaucoma and not self.demo:
                self.mrns = glaucoma_roster(data.get("mrns"))
                self.state = _initial(self.mrns, self.folder, self.demo, self.glaucoma)
            elif action == "start" and phase in {"idle", "ready", "error"}:
                if not self.mrns:
                    raise ValueError("請先核對名單。")
                login = PortalCredentials(*credentials(data.get("username"), data.get("password"))).validate()
                self.state = _initial(self.mrns, self.folder, self.demo, self.glaucoma)
                self.result = None
                self._phase("scan", "正在確認院內登入與 PRQ 權限。" if not self.demo else "正在準備模擬資料。")
                self._spawn(self._run, login)
            elif action == "download" and phase == "choose":
                selected = data.get("selected")
                allowed = {o["name"] for o in self.state["options"]}
                if not isinstance(selected, list) or not all(isinstance(n, str) and n in allowed for n in selected):
                    raise ValueError("選取的項目不在清單內。")
                self.choice = set(selected)
                self.state["options"] = []
                self._phase("download", "依序讀取病歷、數值、手術及報告附件。可暫停或下次登入續抓。"
                            if self.glaucoma else "依序讀取病歷、數值、手術、報告附件及審查。可暫停或下次登入續抓。")
            elif action == "access" and phase == "access":
                prompt = self.state["access"]
                allowed = {o["code"] for o in prompt["options"] if o["label"]} | {""}
                code = data.get("code")
                if data.get("id") != prompt["id"] or not isinstance(code, str) or code not in allowed:
                    raise ValueError("調閱確認已失效或選項無效。")
                self.reason = code
                self.state.pop("access")
                self._phase(*self.before_access)
            elif action == "pause" and phase in {"scan", "download"}:
                self.before_pause = phase, self.state["message"]
                self._phase("paused", "進行中的請求完成後就會停止，已取得的資料會留在本機。")
            elif action == "resume" and phase == "paused":
                self._phase(*self.before_pause)
            elif action == "export" and phase == "ready":
                self._phase("export", "正在寫入未加密 ZIP 並核對每個檔案的 SHA-256。")
                self._spawn(self._export)
            else:
                raise ValueError("目前無法執行這個操作。")
            return copy.deepcopy(self.state)

    def checkpoint(self):
        with self.cv:
            self.cv.wait_for(lambda: self.stopping.is_set() or self.state["phase"] != "paused")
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
            self.state["issues"] = sum(p["issues"] for p in self.state["patients"])
        if self.demo:
            self.sleep(0.04)

    def counts(self, slot):
        with self.cv:
            fields = GLAUCOMA_COUNTS if self.glaucoma else COUNTS
            return {k: self.state["patients"][slot - 1][k] for k in fields}

    def access(self, mrn, options):
        if getattr(self, "repair", False):
            return ""
        with self.cv:
            self.checkpoint()
            if mrn != self.current or mrn not in self.mrns:
                return ""
            self.before_access = self.state["phase"], self.state["message"]
            self.reason = None
            self.state["access"] = {"id": secrets.token_hex(16), "mrn": mrn, "options": options}
            self._phase("access", "僅在符合實際用途且已獲授權時送出。程式不會代選或記住調閱原因。")
            prompt = getattr(self.gateway, "pending_access", None)
            if prompt:
                prompt.set()
            try:
                self.cv.wait_for(lambda: self.stopping.is_set() or self.reason is not None)
            finally:
                if prompt:
                    prompt.clear()
            self.checkpoint()
            return self.reason

    def choose(self, options):
        with self.cv:
            self.checkpoint()
            self.choice = None
            self.state["options"] = options
            self._phase("choose", "核對要取得報告與附件的眼科醫囑。門診 SOAP、數值與手術會另外收集。"
                        if self.glaucoma else "預選三類視網膜檢查。SOAP、數值、IVI 相關紀錄與審查會另外收集。")
            self.cv.wait_for(lambda: self.stopping.is_set() or self.choice is not None)
            self.checkpoint()
            return self.choice

    def _run(self, login):
        try:
            with self.connector(login, self) as sdk:
                result = collect(self, sdk, login.username)
            with self.cv:
                self.checkpoint()
                self.result = result
                message = ("有待核對項目，可重新登入補抓，或匯出已取得的內容與缺漏清單。"
                           if self.state["issues"] else "讀取結束，請核對各類筆數。院方未提供的資料可能無法取得。")
                self._phase("ready", message)
            return
        except Stopped:
            return
        except NoVerifiedPatients:
            message = "所有病人均未完成身分或調閱確認，未產生匯出檔案。"
        except SDKError as exc:
            message = f"{failure_message(exc)} ({error_info(exc).code})"
        except (OSError, sqlite3.Error):
            message = "無法寫入本機資料，請檢查可用空間和資料夾權限。"
        except Exception as exc:
            message = f"作業中斷，請重新登入續抓。錯誤類別 {type(exc).__name__}"
        with self.cv:
            self._phase("error", message)

    def _export(self):
        try:
            schema = archive.GLAUCOMA_SCHEMA if self.glaucoma else archive.SCHEMA
            path = archive.export_zip(self.folder / "exports", *self.result, demo=self.demo,
                                      checkpoint=self.checkpoint, schema=schema)
            with self.cv:
                self.state["output"] = str(path)
                self.result = None
                self._phase("done", "ZIP 檔案校驗通過。請一併查看清單中的待核對項目。")
        except Stopped:
            pass
        except (OSError, BadZipFile, ValueError, KeyError):
            with self.cv:
                self._phase("ready", "打包或校驗失敗。請檢查磁碟空間，或重新登入補抓缺失或損壞的檔案。")
