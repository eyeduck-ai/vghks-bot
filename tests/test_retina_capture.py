"""Main-account local IVI extraction with synthetic reports and deterministic worker boundaries."""
import hashlib
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from async_helpers import wait_event, wait_until
from retina_demo import legacy_bundle

from vghks_bot.bot import BotApplication
from vghks_bot.image_analysis import ImageAnalysis
from vghks_bot.retina_case import all_images
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings

COHORT = "c" * 32


class RetinaCaptureTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.app = BotApplication(Settings(), self.root / "app", BotSyntheticSDK)
        self.addCleanup(self.app.close)
        key = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(key)
        self.tool = self.work.retina
        self.tool.library.import_zip(legacy_bundle(self.root / "demo"))
        self.members("DEMO1", "DEMO2")
        self.scope = {"cohort": COHORT, "mrn": "DEMO1"}

    def members(self, *mrns):
        members = [{"account_id": self.work.account_id, "mrn": mrn} for mrn in mrns]
        self.work.analysis.store.save_document("analysis_cohorts", {"id": COHORT, "members": members})

    def finish(self):
        wait_until(lambda: self.tool.capture.worker is None, label="local extraction complete")
        return self.tool.status(COHORT).get("capture", {})

    def read(self):
        return self.tool.handle("read", self.scope)

    def test_progress_uses_existing_cache_and_new_images_only(self):
        initial = self.read()
        self.assertTrue(initial["capture_key"])
        image = next(all_images(initial))
        self.tool.library.annotate("DEMO1", initial["version"],
                                   {"kind": "image", "id": image["id"], "eye": "OD", "cst": 280})
        self.tool.state.update(active=True, kind="queue", mrn="DEMO2")
        before = dict(self.tool.state)
        candidate = {"name": "CST", "value": 300, "eye": "OD", "unit": "µm"}
        with patch("vghks_bot.retina_vision.analyze", return_value={
                "status": "ok", "eye": "OD", "metrics": [candidate]}) as recognize:
            started = self.tool.handle("capture", self.scope)
            self.assertTrue(started["active"])
            done = self.finish()
            self.assertGreater(started["started_ms"], 0)
            self.assertEqual(done["started_ms"], started["started_ms"])
            self.assertEqual((done["count"], done["total"]), (12, 12))
            self.assertFalse(done["active"] or done["failed"])
            self.assertEqual(self.tool.state, before)
            self.assertEqual(recognize.call_count, 12)
            self.assertTrue(all(call.kwargs["ocr"] for call in recognize.call_args_list))
            current = self.read()
            self.assertNotIn("capture_key", current)
            reviewed = next(all_images(current))
            self.assertEqual(reviewed["metrics"][0]["value"], 280)
            self.assertEqual(reviewed["ocr_metrics"], [candidate])
            self.tool.handle("capture", {**self.scope, "manual": True})
            self.finish()
            self.assertEqual(recognize.call_count, 12)
            data = b"synthetic-later-image"
            (self.root / "later.jpg").write_bytes(data)
            asset = {"path": "later.jpg", "media_type": "image/jpeg", "sha256": hashlib.sha256(data).hexdigest()}
            report = {"mrn": "DEMO1", "id": "later", "name": "Microsonography", "selection": "selected",
                      "execution_date": "2025-01-14", "attachments": [{**asset, "id": "new", "status": "ready"}]}
            self.tool.library.save_live({"mrn": "DEMO1", "status": "collected", "orders": [report],
                                         "files": [asset]}, self.root, partial=True)
            self.assertNotEqual(initial["capture_key"], self.read()["capture_key"])
            self.tool.handle("capture", self.scope)
            self.finish()
            self.assertEqual(recognize.call_count, 13)
            self.assertEqual(recognize.call_args.args[0], data)

    def test_switch_keeps_selected_jobs_and_only_reports_current_patient_in_tool(self):
        data = b"second synthetic patient"
        (self.root / "second.jpg").write_bytes(data)
        asset = {"path": "second.jpg", "media_type": "image/jpeg", "sha256": hashlib.sha256(data).hexdigest()}
        report = {"mrn": "DEMO2", "id": "extra", "name": "Microsonography", "selection": "selected",
                  "execution_date": "2025-01-14", "attachments": [{**asset, "id": "extra", "status": "ready"}]}
        self.tool.library.save_live({"mrn": "DEMO2", "status": "collected", "orders": [report],
                                     "files": [asset]}, self.root, partial=True)
        entered, release = threading.Event(), threading.Event()
        other = {**self.scope, "mrn": "DEMO2"}

        def held(*args, **kwargs):
            entered.set()
            wait_event(release, label="release first reader")
            return {"status": "ok", "eye": "OD"}

        with patch("vghks_bot.retina_vision.analyze", side_effect=held) as recognize:
            try:
                self.tool.handle("capture", self.scope)
                wait_event(entered, label="first reader started")
                worker = self.tool.capture.worker
                for target in (other, self.scope, other):
                    self.tool.handle("capture", target)
                    self.assertIs(worker, self.tool.capture.worker)
                second = self.tool.status(COHORT)["capture"]
                self.assertTrue(second["queued"])
                self.assertEqual(second["mrn"], "DEMO2")
                first = self.tool.handle("status", self.scope)["capture"]
                self.assertEqual((first["mrn"], first["count"]), ("DEMO1", 1))
                rows = self.tool.capture.background()
                self.assertEqual([r["state"] for r in rows], ["running", "queued"])
                self.assertEqual([r["done"] for r in rows], [0, 0])
                self.assertEqual([r["total"] for r in rows], [12, 1])
                self.assertEqual(len({UUID(r["id"]) for r in rows}), 2)
                for row in rows:
                    self.assertEqual(set(row), {"id", "state", "done", "total", "finished_at"})
                account = self.app.login({"username": "SWITCH", "password": "synthetic"})["account"]
                self.app.activate(account["id"])
                self.assertEqual(self.app.workspace(account["id"]).retina.capture.background(), [])
                # Returning may also refresh an expired hospital session. No
                # sign-out took place, so both local selections must survive.
                self.work.gateway.online = False
                self.assertEqual(self.app.activate(self.work.account_id)["status"], "ready")
                self.assertEqual(self.tool.capture.background(), rows)
            finally:
                release.set()
            self.finish()
            self.assertEqual(recognize.call_count, 13)
        done = self.tool.capture.background()
        self.assertEqual([r["id"] for r in done], [r["id"] for r in rows])
        self.assertEqual([(r["state"], r["done"], r["total"]) for r in done],
                         [("completed", 12, 12), ("completed", 1, 1)])
        self.assertTrue(all(r["finished_at"] > 0 for r in done))
        with patch("vghks_bot.retina_capture.time", return_value=time() + 301):
            self.assertEqual(self.tool.capture.background(), [])
        for target in (self.scope, other):
            self.assertNotIn("capture_key", self.tool.handle("read", target))

    def test_stop_logout_and_membership_revocation_discard_inflight_results(self):
        entered, release = threading.Event(), threading.Event()

        def held(*args, **kwargs):
            entered.set()
            wait_event(release, label="release local OCR")
            return {"status": "ok", "eye": "OD"}

        with patch("vghks_bot.retina_vision.analyze", side_effect=held):
            for step in ("stop", "remove", "context", "logout"):
                with self.subTest(step=step):
                    entered.clear()
                    release.clear()
                    self.members("DEMO1", "DEMO2")
                    self.tool.handle("capture", self.scope)
                    try:
                        wait_event(entered, label="recognition in progress")
                        if step == "stop":
                            self.tool.handle("capture_stop", self.scope)
                        elif step == "remove":
                            self.members("DEMO2")
                        elif step == "context":
                            self.app.context_token = "changed"
                        else:
                            self.work.logout()
                    finally:
                        release.set()
                        state = self.finish()
                    self.assertIsNone(state.get("mrn"))
                    self.assertTrue(all(not i["eye"] for i in all_images(self.tool.library.read("DEMO1"))))

    def test_offline_local_capture_reports_partial_and_manual_retry_has_new_id(self):
        self.app.offline(self.work.account_id)
        with patch("vghks_bot.retina_workbench.connect", side_effect=AssertionError) as connect:
            with patch("vghks_bot.retina_vision.analyze", return_value={"status": "unavailable"}):
                self.tool.handle("capture", self.scope)
                self.assertTrue(self.finish()["failed"])
            old, = self.tool.capture.background()
            self.assertEqual((old["state"], old["done"]), ("partial", 12))
            with patch("vghks_bot.retina_vision.analyze", return_value={"status": "ok", "eye": "OD"}):
                self.tool.handle("capture", {**self.scope, "manual": True})
                self.assertFalse(self.finish()["failed"])
            _, retry = self.tool.capture.background()
            self.assertNotEqual(old["id"], retry["id"])
            self.assertEqual(retry["state"], "completed")
            connect.assert_not_called()

    def test_sector_upgrade_rechecks_located_and_unconfirmed_centres(self):
        image = {"asset": "sample", "mime": "image/jpeg"}
        with patch("vghks_bot.retina_vision.CST_VERSION", "fovea-2"):
            eye, old = ImageAnalysis.retina_keys(image, {})
        prior = {"versions": {"cst": "fovea-2"}, "processors": {"cst": old, "laterality": eye}}
        current = ImageAnalysis.retina_keys(image, {})
        self.assertNotEqual(current, (eye, old))
        self.assertEqual(ImageAnalysis.retina_keys(image, {**prior, "metrics_status": "not_applicable"}), (eye, old))
        for state in ({"metrics_status": "unconfirmed"}, {},
                      {"metrics_status": "ok", "metrics": [{"name": "CST", "value": 271, "bbox": {"x0": .5}}]}):
            with self.subTest(state=state):
                self.assertEqual(ImageAnalysis.retina_keys(image, {**prior, **state}), current)

    def test_legacy_upgrade_preserves_verified_centre_and_skips_non_table_images(self):
        first = next(all_images(self.read()))
        candidate = {"name": "CST", "value": 280, "eye": "OD", "unit": "µm"}
        original = self.tool.library.blob("DEMO1", first["asset"])[0]

        def legacy(content, mime, **options):
            return {"status": "ok", "eye": "OD", "metrics": [candidate] if content == original else [],
                    "metrics_status": "ok" if content == original else "not_applicable"}

        with patch("vghks_bot.retina_vision.CST_VERSION", "fovea-1"), \
                patch("vghks_bot.retina_vision.analyze", side_effect=legacy):
            self.tool.handle("capture", self.scope)
            self.finish()
            old = self.read()
            self.assertNotIn("capture_key", old)
            self.tool.library.annotate("DEMO1", old["version"],
                                       {"kind": "image", "id": first["id"], "eye": "OD", "cst": 278})
        self.assertIn("capture_key", self.read())
        located = {**candidate, "bbox": {"x0": .1, "y0": .3, "x1": .2, "y1": .4}}
        with patch("vghks_bot.retina_vision.analyze", return_value={
                "status": "ok", "eye": "OD", "metrics": [located]}) as recognize:
            self.tool.handle("capture", self.scope)
            self.finish()
            recognize.assert_called_once()
            self.assertEqual(recognize.call_args.args[0], original)
            self.assertEqual(recognize.call_args.kwargs["prior"]["eye"], "OD")
            self.assertTrue(recognize.call_args.kwargs["ocr"])
        current = self.read()
        self.assertNotIn("capture_key", current)
        image = next(all_images(current))
        self.assertEqual(image["metrics"][0]["value"], 278)
        self.assertEqual(image["ocr_metrics"], [located])

    def test_rejects_unowned_or_disabled_capture(self):
        with patch("vghks_bot.biometry.biometry_variant", return_value="lite"):
            self.assertNotIn("capture_key", self.read())
            with self.assertRaises(ValueError):
                self.tool.handle("capture", self.scope)
        with patch.object(self.app, "read_only", True), self.assertRaises(ValueError):
            self.tool.handle("capture", self.scope)
        self.members("DEMO2")
        with self.assertRaises(ValueError):
            self.tool.handle("capture", self.scope)
        self.assertFalse(self.tool.busy())
