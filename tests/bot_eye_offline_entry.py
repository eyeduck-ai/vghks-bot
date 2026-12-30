"""Exercise the real portable ZIP round trip with an isolated, offline browser and synthetic SDK."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


def create_batch(directory):
    from async_helpers import wait_workspace_task
    from test_eye_export import MRN, SECOND, EyeSDK
    from vghks_sdk.models import BinaryAsset

    from tools.browser_bot_fixture import synthetic_pdf, synthetic_png
    from vghks_bot.bot import BotApplication
    from vghks_bot.settings import Settings, today

    class PortableSDK(EyeSDK):
        cataract_order_name = "Microsonography"

        def reports(self, rows):
            # Include OCT and a cataract study within the default timeline.
            result = []
            for row in rows:
                if row.name == self.cataract_order_name:
                    row = replace(row, order_date=today().isoformat(), execution_date=today().isoformat())
                    result.append(replace(row, name="DBR, free charge"))
                result.append(row)
            return result

        def order_history(self, *args, **kwargs):
            return self.reports(super().order_history(*args, **kwargs))

        def case_orders(self, case):
            return self.reports(super().case_orders(case))

        def download_pdf(self, reference):
            return BinaryAsset(synthetic_pdf("SYNTHETIC ONLY - REPORT"), "application/pdf")

        def surgery_note(self, reference):
            return BinaryAsset(synthetic_pdf("SYNTHETIC ONLY - SURGERY"), "application/pdf")

        def download_image(self, reference):
            return BinaryAsset(synthetic_png(1), "image/png")

    app = BotApplication(Settings(), directory / "source", PortableSDK)
    try:
        key = app.login({"username": "TEST", "password": "synthetic", "remember": False})["account"]["id"]
        work = app.workspace(key)

        def run(**values):
            job = wait_workspace_task(work, work.review.start(values)["task_id"])
            assert job["status"] == "completed", job["message"]

        patients = [MRN, SECOND]
        identifiers = "\n".join(patients)
        run(kind="resolve", identifiers=identifiers)
        group = work.review.save_set({"mrns": identifiers})
        cohort = work.review.cohort({"set_id": group["id"], "module": "eyeExport"})
        run(kind="eye_export", cohort_id=cohort["id"])
        with work.eye_export.download({"cohort_id": cohort["id"], "mrns": patients}) as (path, name, missing):
            assert missing == 0
            return shutil.copyfile(path, directory / name), patients
    finally:
        app.close()


def browser_test(preview):
    from playwright.sync_api import expect, sync_playwright

    origin, token, archive, (first, second) = json.load(sys.stdin)
    assert urlsplit(origin).hostname == "127.0.0.1"
    errors = []
    with sync_playwright() as client:
        browser = client.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1480, "height": 920}, service_workers="block")
        page.set_default_timeout(15000)

        def check_request(route):
            url = route.request.url
            if not url.startswith(origin + "/"):
                errors.append("unexpected external request")
                return route.abort()
            path = urlsplit(url).path
            if path.endswith(("/tasks/start", "/analysis/start", "/queue", "/retina/refresh",
                              "/accounts/login", "/pacs/open", "/sheet-sync/run", "/surgery/preview")):
                errors.append(("unexpected download or sync", path))
            route.continue_()

        page.route("**/*", check_request)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("response", lambda res: errors.append((res.status, urlsplit(res.url).path)) if res.status >= 400 else None)
        find = page.frame_locator("#moduleFrame").locator
        cataract = page.frame_locator("#cataractFrame")
        detail = page.locator("#reviewDetail")

        def screenshot(name):
            if preview:
                preview.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=preview / ("eye-offline-" + name + ".png"))

        try:
            page.goto(origin + "/#" + token)
            page.locator("#entryDatabases").click()
            page.locator("#eyeImportFile").set_input_files(archive)
            for width, height, name in ((1480, 920, "import"), (430, 810, "import-narrow")):
                page.set_viewport_size({"width": width, "height": height})
                dialog = page.locator("#databaseDialog")
                expect(dialog).to_be_visible()
                screenshot(name)
                assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth + 1 && d.offsetWidth <= innerWidth")
            page.set_viewport_size({"width": 1480, "height": 920})
            with page.expect_response("**/databases/import-eye") as imported:
                page.locator("#eyeImportSubmit").click()
            assert imported.value.ok, imported.value.text()
            expect(detail).to_contain_text(first)
            expect(detail).to_contain_text("合成病歷")
            expect(page.locator("#toolRunSummary")).to_contain_text("歷次門診 SOAP")
            expect(page.locator(".patient-select")).to_have_count(2)
            for control, content in (("病人基本資料", first), ("歷年數值類報告", "0.4"),
                                     ("該次數值類報告", "0.4"), ("該次醫囑清單", "Microsonography"),
                                     ("歷年醫囑清單", "Microsonography")):
                detail.get_by_role("button", name=control).click()
                if control.startswith("該次"):
                    page.locator(".history-current-choices button").filter(has_text="LEGACY").click()
                expect(page.locator("#dataContent")).to_contain_text(content)
                if control == "歷年醫囑清單":
                    order = page.locator(".history-order-table tr").filter(has_text=content)
                    order.get_by_role("button", name="查看內容").click()
                    expect(page.locator("#dataContent")).to_contain_text("合成文字報告")
                page.locator('[data-close="dataDialog"]').click()
            screenshot("review")
            page.locator('[data-tool="cataract"]').click()
            expect(cataract.locator("#analysisPatientRows button")).to_have_count(2)
            expect(cataract.locator("#analysisResults")).to_contain_text("合成病歷")
            expect(cataract.locator("#analysisResults")).to_contain_text("0.4")
            expect(cataract.locator("#cataractUpdate")).to_be_hidden()
            cataract.get_by_role("button", name="數值+醫囑報告", exact=True).click()
            expect(cataract.locator("#analysisResults")).to_contain_text("DBR, free charge")
            cataract.locator(".cataract-order-row").first.click()
            expect(cataract.locator("#analysisResults")).to_contain_text("合成文字報告")
            cataract.locator(f'button[data-patient-mrn="{second}"]').click()
            expect(cataract.locator(".cataract-result-heading")).to_contain_text(second)
            page.locator('[data-tool="retina"]').click()
            expect(find("#r-rows button")).to_have_count(2)
            expect(find(".rt-day").first).to_be_visible()
            expect(find("#r-queue")).to_be_hidden()
            expect(find("#r-refresh")).to_be_hidden()
            find(".rt-report .rt-next").first.click()
            expect(find(".rt-photo img").first).to_be_visible()
            expect(find(".rt-photo img").first).to_have_js_property("complete", True)
            assert find(".rt-photo img").first.evaluate("img => img.naturalWidth > 0")
            screenshot("retina")
            page.locator('[data-tool="glaucoma"]').click()
            expect(find("#g-reason")).to_have_text("本機檢閱")
            expect(find("#r-rows button")).to_have_count(2)
            expect(find(".g-day").first).to_be_visible()
            expect(find("#r-refresh")).to_be_hidden()
            find(".rt-soap").first.click()
            expect(find("#g-body .soap-view")).to_contain_text("合成病歷")
            find("#g-close").click()
            page.set_viewport_size({"width": 430, "height": 810})
            expect(find("#r-patients")).to_be_hidden()
            assert find("body").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            screenshot("narrow")
            page.set_viewport_size({"width": 1480, "height": 920})
            page.locator('[data-tool="surgery"]').click()
            expect(find("#surgeryCandidates .surgery-candidate").first).to_contain_text("CATA")
            expect(find("#previewSheet")).to_be_hidden()
            expect(page.locator("#sheetSyncPanel")).to_be_hidden()
            find(f'input[data-handoff-mrn="{second}"]').check()
            find("#analysisHandoffSelected").click()
            expect(page.locator('#handoffModule option[value="eyeExport"]')).to_have_count(0)
            page.locator("#handoffModule").select_option("review")
            page.locator("#handoffOpen").click()
            expect(detail).to_contain_text(second)
            page.reload()
            expect(detail).to_contain_text("合成病歷")
            expect(page.locator(".patient-select")).to_have_count(2)
            page.locator("#manageDatabases").click()
            cards = page.locator("#databaseEntries article")
            expect(cards).to_have_count(2)
            cards.filter(has_text="我的資料庫").get_by_role("button", name="開啟使用").click()
            expect(page.locator("#entry")).to_be_visible()
            page.locator("#entryDatabases").click()
            cards.filter(has_text="眼科離線測試").get_by_role("button", name="開啟使用").click()
            expect(detail).to_contain_text("合成病歷")
            page.locator('[data-tool="cataract"]').click()
            expect(cataract.locator("#analysisPatientRows button")).to_have_count(2)
            expect(cataract.locator("#analysisResults")).to_contain_text("合成病歷")
            page.locator("#manageDatabases").click()
            cards.filter(has_text="眼科離線測試").get_by_role("button", name="唯讀檢閱").click()
            expect(page.locator("#databaseReadonlyBadge")).to_be_visible()
            expect(detail).to_contain_text("合成病歷")
            page.locator('[data-tool="cataract"]').click()
            expect(cataract.locator("#analysisResults")).to_contain_text("合成病歷")
            expect(cataract.locator("#analysisPatientRows input").first).to_be_disabled()
            page.locator("#toolEditSetup").click()
            expect(page.locator("#toolStart")).to_be_enabled()
            page.locator("#toolStart").click()
            expect(page.locator("#toolSetupBody")).to_be_hidden()
            expect(cataract.locator("#analysisResults")).to_contain_text("合成病歷")
            assert not errors, errors
        except Exception:
            screenshot("failed")
            print(errors, page.locator("body").inner_text()[-800:], file=sys.stderr)
            for selector in ("#moduleFrame", "#cataractFrame"):
                if page.locator(selector).is_visible():
                    print(page.frame_locator(selector).locator("body").inner_text(timeout=2000)[:800], file=sys.stderr)
            raise
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--preview-dir", type=Path)
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.browser:
        return browser_test(args.preview_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from vghks_bot.bot_server import BotServer
    from vghks_bot.databases import DatabaseManager
    from vghks_bot.settings import Settings

    attempts = []

    def no_sdk(*_args, **_kwargs):
        attempts.append(True)
        raise AssertionError("The imported workspace must never create an SDK client")

    with TemporaryDirectory() as tmp:
        archive, patients = create_batch(Path(tmp))
        manager = DatabaseManager(Path(tmp) / "destination", Settings(), no_sdk)
        try:
            with BotServer(0, manager.current, manager) as server:
                thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                thread.start()
                try:
                    cmd = [args.browser_python, "-X", "utf8", "-B", __file__, "--browser"]
                    if args.preview_dir:
                        cmd.extend(["--preview-dir", str(args.preview_dir)])
                    payload = [server.origin, manager.current.launch_token, str(archive), patients]
                    subprocess.run(cmd, check=True, input=json.dumps(payload), text=True, timeout=120)
                finally:
                    server.shutdown()
                    thread.join(5)
            assert manager.current.eye_offline
            assert not attempts
        finally:
            manager.close()
    print("Offline ZIP, review, reports, four tools, narrow layout, handoff and read-only reopening passed.")


if __name__ == "__main__":
    main()
