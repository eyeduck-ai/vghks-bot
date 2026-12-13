"""Cross-tool admission and local calculation tests. All identifiers are synthetic."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from vghks_sdk import AuthenticationError, RequestError
from vghks_sdk.models import BinaryAsset, PacsImageRef

from vghks_bot.analysis_fetch import clean
from vghks_bot.bot import BotApplication
from vghks_bot.image_analysis import ImageAnalysis
from vghks_bot.performance import Performance, overview
from vghks_bot.resource_gaps import GapLedger, GapReport, retryable
from vghks_bot.retina_library import RetinaLibrary
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings
from vghks_bot.tool_policy import FAMILIES, OWNER

MRN = "TEST001"


class ResourcePolicyTests(unittest.TestCase):
    def test_cross_session_wait_uses_published_asset_only(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = BotApplication(Settings(), folder, BotSyntheticSDK)
        self.addCleanup(app.close)
        workspace = app.workspace(app.login({"username": "LOCAL", "password": "synthetic"})["account"]["id"])
        resources = workspace.resources
        sdk = BotSyntheticSDK(Settings(username="LOCAL"))
        dedicated = resources.dedicated(MRN, sdk, threading.Event())
        ref = clean(PacsImageRef(MRN, "REQ", uid="IMG"))
        entered, release = threading.Event(), threading.Event()

        def serve(request):
            entered.set()
            self.assertTrue(release.wait(3))
            return BinaryAsset(b"\xff\xd8\xffsynthetic\xff\xd9", "image/jpeg")

        def branch(scope=None):
            return resources.branch(MRN, PacsImageRef, "download_pacs_image", ref, dedicated=scope)

        workspace.gateway.connection.orders.download_pacs_image = Mock(side_effect=serve)
        sdk.orders.download_pacs_image = Mock(side_effect=AssertionError("second HTTP request"))
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(branch)
            self.assertTrue(entered.wait(2))
            second = pool.submit(branch, dedicated)
            time.sleep(.05)
            release.set()
            result = first.result()
            joined = second.result()
        self.assertEqual(joined.source, "cache")
        self.assertEqual(result.value["digest"], joined.value["digest"])
        self.assertEqual(overview(workspace)["counts"]["cross_tool"], 1)
        self.assertFalse(resources._active)
        sdk.orders.download_pacs_image.assert_not_called()
        workspace.gateway.connection.orders.download_pacs_image.assert_called_once()

    def test_gap_limits_restart_and_scope(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tracker = GapLedger(RetinaLibrary(folder), "retina")
        report = GapReport()
        report.note("image", "one", {"order": "demo"})
        with patch("vghks_bot.resource_gaps.time.time", return_value=1):
            tracker.commit(MRN, report)
            self.assertFalse(tracker.claim(MRN))
            self.assertIsNone(tracker.earliest(["other"]))
            self.assertIsNone(GapLedger(RetinaLibrary(folder), "other").earliest([MRN]))
        for when in (91, 391, 2191):
            with patch("vghks_bot.resource_gaps.time.time", return_value=when):
                self.assertEqual(tracker.claim(MRN), report.failed)
                tracker.commit(MRN, report)
                self.assertFalse(tracker.claim(MRN))
        self.assertIsNone(tracker.earliest([MRN]))
        denied = GapReport()
        denied.note("soap", "two", {"visit": "demo"})
        tracker.commit(MRN, denied)
        self.assertIsNotNone(tracker.earliest([MRN]))
        denied.block("soap", "two")
        tracker.commit(MRN, denied)
        self.assertIsNone(tracker.earliest([MRN]))
        self.assertFalse(denied.attempted)
        for exc in (AuthenticationError("synthetic"), RequestError("denied", status_code=403),
                    RequestError("auth", status_code=408, category="HTTP", code="AUTH_EXPIRED", retry_safe=True),
                    RequestError("busy", status_code=503, category="HTTP", retry_safe=True),
                    RequestError("write", status_code=408, category="HTTP", retry_safe=False), ValueError("x")):
            self.assertFalse(retryable(exc))
        self.assertNotIn("sheet_sync", FAMILIES)
        self.assertEqual(OWNER["analysis"], "cataract")

    def test_feature_change_reuses_eye_and_thickness_across_versions(self):
        meter = Performance()
        engine = ImageAnalysis(meter)
        image = {"asset": "f" * 64, "mime": "image/jpeg", "exam": "Microsonography"}
        load = Mock(return_value=(b"synthetic", "image/jpeg"))
        model = Mock(return_value=[{"name": "IRF", "score": .4}], model="local", version="a")
        response = {"eye": "OS", "status": "ok", "metrics_status": "ok", "metrics": [{"value": 200}]}
        with patch("vghks_bot.retina_vision._read_image", return_value=response) as reader:
            original = engine.retina(load, image, {}, ocr=True, model=model)
            self.assertIsNone(engine.retina(load, image, original, ocr=True, model=model))
            model.version = "b"
            updated = engine.retina(load, image, original, ocr=True, model=model)
        reader.assert_called_once()
        self.assertEqual(load.call_count, 2)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(updated["metrics"], [{"value": 200}])
        self.assertEqual(updated["features"][0]["version"], "b")
        self.assertEqual(meter.snapshot()["counts"]["inference_hits"], 1)

    def test_meter_does_not_retain_an_unbounded_history(self):
        meter = Performance()
        for i in range(500):
            meter.observe("test", i)
        self.assertEqual(meter.snapshot()["timings"]["test"]["n"], 256)
