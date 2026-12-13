import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from async_helpers import HOLD_TIMEOUT, drain_workspace, wait_event

from vghks_bot.bot import BotApplication
from vghks_bot.cataract_queue import CataractQueue
from vghks_bot.request_scheduler import ToolFocus
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings
from vghks_bot.task_manager import AccountQueue, TaskManager, task_kind


def job(kind, key=None):
    state = SimpleNamespace(data={"id": key or kind, "kind": kind})
    source = {
        "analysis": {"analysis": {"id": "synthetic"}},
        "scan": None,
        "list": {"workflow": True},
        "fetch": {"workflow": True},
        "sheet_sync": {"bot_task": {"kind": "review"}, "sheet_sync": True},
        "reclassify": {"status": "completed"},
    }.get(kind, {"bot_task": {"kind": kind}})
    return state, None, source


class AccountQueueTests(unittest.TestCase):
    def setUp(self):
        self.focus = ToolFocus()
        self.sequence = 0
        self.queue = AccountQueue(self.focus.kinds)

    def switch(self, tool):
        self.sequence += 1
        self.focus.update({"client": "test_browser", "tool": tool, "sequence": self.sequence})

    def take(self):
        item = self.queue.get_nowait()
        self.queue.task_done()
        return task_kind(item)

    def test_focus_at_dispatch_preserves_fifo_within_each_tool(self):
        for kind in ["review", "list", "approval_sync", "fetch", "scan", "approval_refresh"]:
            self.queue.put(job(kind))
        self.switch("approvals")
        self.assertEqual(self.take(), "approval_sync")
        self.switch("patients")
        self.assertEqual(self.take(), "list")
        self.assertEqual(self.take(), "fetch")
        self.switch("")
        self.assertEqual([self.take() for _ in range(3)], ["review", "scan", "approval_refresh"])
        self.assertEqual(self.queue.unfinished_tasks, 0)

    def test_writes_unknown_work_and_shutdown_are_barriers(self):
        self.switch("review")
        for kind in ("sheet_sync", "reclassify", "future_job", ""):
            with self.subTest(kind=kind):
                self.queue.put(job("earnings_capture"))
                self.queue.put(job(kind) if kind else None)
                self.queue.put(job("review"))
                self.assertEqual([self.take() for _ in range(3)], ["earnings_capture", kind, "review"])

    def test_cancel_pending_is_safe_and_other_work_eventually_runs(self):
        self.queue.put(job("surgery_schedule"))
        self.queue.put(job("review", "withdrawn"))
        for i in range(AccountQueue.MAX_BYPASSES + 1):
            self.queue.put(job("review", str(i)))
        self.switch("review")
        manager = TaskManager(self.queue)
        self.assertEqual(manager.remove_queued("withdrawn")[0].data["id"], "withdrawn")
        self.assertIsNone(manager.remove_queued("withdrawn"))
        for i in range(AccountQueue.MAX_BYPASSES):
            self.assertEqual(self.queue.get_nowait()[0].data["id"], str(i))
            self.assertIsNone(manager.remove_queued(str(i)))
            self.queue.task_done()
        self.assertEqual(self.take(), "surgery_schedule")
        self.assertEqual(self.take(), "review")
        self.assertEqual(self.queue.unfinished_tasks, 0)

    def test_cataract_can_share_gate_only_with_independent_reads(self):
        def blocked():
            return self.queue.blocks_prefetch("cataract", CataractQueue.COMPATIBLE)

        self.queue.put(job("review"))
        self.assertTrue(blocked())
        self.switch("cataract")
        self.assertFalse(blocked())
        self.queue.get_nowait()
        self.assertFalse(blocked())
        self.switch("review")
        self.assertTrue(blocked())
        self.switch("cataract")
        self.queue.put(job("analysis"))
        self.assertTrue(blocked())
        self.queue.task_done()
        self.assertEqual(self.take(), "analysis")
        for kind in ("analysis", "sheet_sync", "fetch", "reclassify"):
            with self.subTest(kind=kind):
                self.queue.put(job(kind))
                self.assertTrue(blocked())
                self.assertEqual(task_kind(self.queue.get_nowait()), kind)
                self.assertTrue(blocked())
                self.queue.task_done()
                self.assertFalse(blocked())

    def test_focused_read_can_start_while_a_different_tool_is_busy(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        app = BotApplication(Settings(), Path(folder), BotSyntheticSDK)
        self.addCleanup(app.close)
        key = app.login({"username": "AB42", "password": "synthetic"})["account"]["id"]
        work = app.workspace(key)
        work.review.start({"kind": "resolve", "identifiers": "TEST001"})
        drain_workspace(work)
        group = work.review.save_set({"mrns": "TEST001"})
        entered, release, focused = threading.Event(), threading.Event(), threading.Event()
        execute = work.review.execute
        order = []

        def record(state, task):
            order.append(work.gateway.local.task["task_kind"])
            if len(order) == 1:
                entered.set()
                wait_event(release, label="release held task", timeout=HOLD_TIMEOUT)
            if task["kind"] == "surgery_schedule":
                focused.set()
            execute(state, task)

        with patch.object(work.review, "execute", record):
            try:
                ids = [work.review.start({"kind": "approval_sync"})["task_id"]]
                wait_event(entered, label="first task starts")
                ids.append(work.review.start({"kind": "review", "set_id": group["id"]})["task_id"])
                ids.append(work.review.start({"kind": "surgery_schedule"})["task_id"])
                work.gateway.set_focus({"client": "test_browser", "tool": "surgery", "sequence": 1})
                wait_event(focused, label="focused tool starts before releasing first job")
            finally:
                release.set()
                drain_workspace(work)
        self.assertEqual(order, ["approval_sync", "surgery_schedule", "review"])
        self.assertEqual([work.review.task(key)["status"] for key in ids], ["completed"] * 3)
