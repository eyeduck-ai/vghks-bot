import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bot_http import serve_bot
from node_ui import requires_node, run_node_ui

from vghks_bot.bot import BotApplication
from vghks_bot.capture_status import summary
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings


def row(state, age=0):
    return dict(id="private-job-" + state, mrn="SYN001", name="合成病人", state=state, done=3, total=7,
                finished_at=time.time() - age if age else 0)


class CaptureStatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = BotApplication(Settings(), Path(tmp.name), BotSyntheticSDK)
        self.addCleanup(self.app.close)
        self.work = self.login("FIRST")

    def login(self, user):
        key = self.app.login({"username": user, "password": "synthetic"})["account"]["id"]
        return self.app.workspace(key)

    def test_job_counts_are_local_and_notices_are_anonymous_across_accounts(self):
        other = self.login("SECOND")
        calls = list(BotSyntheticSDK.calls)
        with (patch.object(self.work.glaucoma_capture, "background",
                           return_value=[row("running"), row("queued"), row("paused")]),
              patch.object(other.retina.capture, "background",
                           return_value=[row("running"), row("completed", 4), row("partial", 310)]),
              patch.object(other.analysis.biometry, "background", return_value=[row("queued")])):
            first = summary(self.work)
            self.assertIn(dict(tool="glaucoma", jobs=2, running=1, done=6, total=14), first["active"])
            self.assertIn(dict(tool="other", jobs=2, running=1), first["active"])
            self.assertEqual(len(first["notices"]), 1)
            notice = first["notices"][0]
            self.assertEqual((notice["tool"], notice["state"]), ("other", "completed"))
            second = summary(other)
            self.assertEqual(second["notices"][0]["key"], notice["key"])
            self.assertEqual(second["notices"][0]["tool"], "retina")
            for value in ("private-job", "SYN001", "合成病人", other.account_id, "SECOND", "retina", "cataract"):
                self.assertNotIn(value, json.dumps(first, ensure_ascii=False))
            self.assertEqual(BotSyntheticSDK.calls, calls)
            self.app.logout(other.account_id)
            self.assertEqual(summary(self.work)["notices"], [])
            self.assertEqual(summary(other)["active"], [])
            with patch.object(self.app, "read_only", True):
                self.assertEqual(summary(self.work)["active"], [])

    def test_shell_opt_in_and_capture_request_protections(self):
        base = f"/api/accounts/{self.work.account_id}"
        path = base + "/analysis/glaucoma/capture"
        data = dict(command="select", cohort_id="missing", mrn="SYN001")
        with serve_bot(self.app, database_context=True) as client:
            self.assertNotIn("local_capture", client.json(base + "/status")[1])
            status = base + "/status?capture=1"
            self.assertEqual(client.read(status, auth=False)[0], 401)
            code, response = client.json(status)
            self.assertEqual(code, 200)
            self.assertEqual(response["local_capture"]["context"], self.app.context_token)
            self.assertEqual(response["local_capture"]["active"], [])
            self.assertEqual(client.read(path, data, csrf=False)[0], 403)
            self.assertEqual(client.read(path, data)[0], 400)
            with patch.object(self.app, "read_only", True):
                self.assertEqual(client.read(path, data)[0], 400)
            self.assertFalse(self.work.glaucoma_capture.selected)

    @requires_node
    def test_progress_and_notice_lifecycle(self):
        run_node_ui("capture_progress_ui.js")
