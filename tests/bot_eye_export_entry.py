"""Exercise the outpatient shell and the real archive download with synthetic patients only."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import ZipFile

FIRST, SECOND = "000001", "000002"
EXTENDED = {"order_non_eye_text", "order_non_eye_files", "non_eye_numeric", "inpatient_visits",
            "inpatient_scans", "discharge_scans", "progress_scans"}
REQUESTED = {"order_non_eye_text", "inpatient_visits", "inpatient_scans", "progress_scans"}
SCAN_LABELS = {"inpatient_scans": "住院-記錄-入院紀錄", "progress_scans": "住院-紀錄-病程記錄",
               "discharge_scans": "出院摘要"}


def browser_test(preview):
    from playwright.sync_api import expect, sync_playwright

    origin, token, readonly = json.load(sys.stdin)
    assert urlsplit(origin).hostname == "127.0.0.1"
    errors, calls = [], []
    with sync_playwright() as client:
        browser = client.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1480, "height": 920}, service_workers="block")
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("response", lambda res: errors.append((res.status, urlsplit(res.url).path)) if res.status >= 400 else None)
        page.on("request", lambda req: calls.append(req.post_data_json)
                if req.url.endswith("/tasks/start") else None)
        find = page.frame_locator("#moduleFrame").locator
        entry = page.locator('.workspace-nav-outpatient [data-tool="eyeExport"]')

        def screenshot(name):
            if preview:
                preview.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=preview / ("eye-export-" + name + ".png"))

        def check_extended(flags):
            assert all(type(flags[key]) is bool for key in EXTENDED)
            assert {key for key in EXTENDED if flags[key]} == REQUESTED

        def check_zip():
            with page.expect_request("**/eye-export/download") as request, page.expect_download() as saving:
                find("#confirm-download").click()
            payload = request.value.post_data_json
            assert set(payload) == {"cohort_id", "task_id", "contacts", "categories"}
            flags = payload["categories"]
            assert len(flags) == 28 and all(type(value) is bool for value in flags.values())
            check_extended(flags)
            assert all(flags[key] for key in ("order_oct_files", "order_oct_text", "scans", "approvals"))
            assert not flags["order_fundus_files"] and not flags["order_visual_field_text"]
            assert payload["cohort_id"] and payload["task_id"] and payload["contacts"] is False
            download = saving.value
            assert download.suggested_filename.endswith(".zip")
            with ZipFile(download.path()) as output:
                index = json.loads(output.read("manifest.json"))
                assert [p["mrn"] for p in index["patients"]] == [FIRST, SECOND]
                assert index["patient_count"] == 2
                assert index["options"]["all_surgeries"] is True
                assert index["options"] == dict(flags, contacts=False)
                assert index["incomplete_count"] == 0
                for item in index["patients"]:
                    record = json.loads(output.read(item["path"]))
                    assert len([v for v in record["visits"] if v["case_type"] == "O"]) == 4
                    admissions = [v for v in record["visits"] if v["case_type"] == "A"]
                    if item["mrn"] == FIRST:
                        admission, = admissions
                        assert admission["case_no"] == "IPD1" and admission["visit_date"] == "2025-02-03"
                        assert admission["section_name"] == "內科"
                        assert "numeric" not in admission and "soap" not in admission
                        assert {s["category_label"] for s in record["scans"]} == {
                            label for option, label in SCAN_LABELS.items() if option in REQUESTED}
                    else:
                        assert not admissions
                    assert item["files"] == (3 if item["mrn"] == FIRST else 0)
                    assert "national_id" not in record["profile"]
            expect(find("#download-status")).to_contain_text("已建立整批 2 位")

        def check_batch():
            expect(find("#batch-state")).to_contain_text("已完成", timeout=30000)
            expect(find("#batch-state")).to_contain_text("2 / 2 位")
            expect(find("#batch progress")).to_have_attribute("value", "2")
            expect(find("#ready")).to_have_text("2 位")
            expect(find("#gaps")).to_be_hidden()
            expect(find("#download")).to_have_text("下載整批 ZIP")
            expect(find("#download")).to_be_enabled()
            expect(find("#batch footer")).to_contain_text("匯入")
            expect(find(".patient-rail, [data-patient-mrn], #r-handoff, [data-handoff-mrn]")).to_have_count(0)
            assert not any(mrn in find("main").inner_text() for mrn in (FIRST, SECOND))

        def open_task():
            page.locator('[data-page="tasks"]').click()
            page.locator("#taskQuery").fill(SECOND)
            task = page.locator("#taskList .task-row").filter(has_text="眼科資料打包")
            expect(task).to_have_count(1)
            task.get_by_role("button", name="查看打包").click()
            expect(page.locator("#moduleFrame")).to_be_visible()

        try:
            page.goto(origin + "/#" + token)
            entry.click()
            expect(page.locator("#eyeExportOptions")).to_be_visible()
            if readonly:
                expect(page.locator("#toolStart")).to_have_text("開啟本機資料")
                page.locator("#toolStart").click()
                check_batch()
                expect(find("#batch-action")).to_be_hidden()
                find("#download").click()
                check_zip()
                assert not calls
                assert not errors, errors
                return
            page.locator("#toolIdentifier").evaluate("""(field, value) => {
              const data = new DataTransfer();
              data.setData("text/plain", value);
              field.dispatchEvent(new ClipboardEvent("paste", {clipboardData:data, bubbles:true, cancelable:true}));
            }""", "000099\r\n" + FIRST + "\r\n" + SECOND + "，" + FIRST)
            expect(page.locator("#eyeResumeLookup")).to_be_visible()
            expect(page.locator("#toolIdentifierPending .patient-lookup-state")).to_have_text(["待續查", "待續查"])
            expect(page.locator("#toolStart")).to_be_disabled()
            assert len([v for v in calls if v.get("kind") == "resolve"]) == 1
            dismiss = page.locator('#toolLookupErrors [aria-label="移除失敗紀錄 000099"]')
            expect(dismiss.locator('svg.icon[aria-hidden="true"]')).to_be_visible()
            expect(dismiss).to_have_attribute("title", "移除此則警告")
            dismiss.click()
            expect(page.locator("#toolLookupErrors")).not_to_contain_text("000099")
            expect(page.locator("#toolIdentifierPending .patient-lookup-token")).to_have_text([FIRST, SECOND])
            page.locator("#eyeResumeLookup").click()
            expect(page.locator("#toolSelectedCount")).to_have_text("2 位病人")
            expect(page.locator("#toolStart")).to_be_enabled()
            field = page.locator("#toolIdentifier")
            field.press_sequentially("123")
            page.wait_for_timeout(900)  # Pause beyond the former 700 ms automatic lookup.
            expect(field).to_have_value("123")
            expect(page.locator("#toolStart")).to_be_disabled()
            assert len([v for v in calls if v.get("kind") == "resolve"]) == 2
            field.press_sequentially("456")
            expect(field).to_have_value("123456")
            with page.expect_request("**/tasks/start") as lookup:
                field.press("Tab")
            assert lookup.value.post_data_json["identifiers"] == "123456"
            expect(field).to_have_value("")
            expect(page.locator("#toolLookupErrors")).to_contain_text("123456")
            expect(page.locator("#toolStart")).to_be_enabled()
            expect(page.locator("#eyeSelectAll")).to_be_checked()
            expect(page.locator("#eyeFileOptions [data-option]")).to_have_count(28)
            expect(page.locator("#eyeFileOptions [data-option]:checked")).to_have_count(20)
            expect(page.locator("#eyeSelectExtended")).not_to_be_checked()
            expect(page.locator(".eye-scope-extension [data-option]:checked")).to_have_count(0)
            expect(page.locator(".eye-scope-extension")).to_contain_text("未含電子病歷全文")
            expect(page.locator(".eye-scope-extension")).to_contain_text("歷年數值已包含全科")
            for selector in ("#eyeGroupOrders", "#eyeRowOct", "#eyeRowFag", "#eyeScans", "#eyeApprovals"):
                expect(page.locator(selector)).to_be_checked()
            screenshot("options")
            page.set_viewport_size({"width": 390, "height": 812})
            assert page.locator("#eyeFileOptions").evaluate("el=>el.scrollWidth <= el.clientWidth + 1")
            page.locator("#eyeGroupOrders").scroll_into_view_if_needed()
            screenshot("options-narrow")
            page.locator("#eyeSelectExtended").press("Space")
            expect(page.locator(".eye-scope-extension [data-option]:checked")).to_have_count(7)
            expect(page.locator("#eyeGroupNonEyeOrders")).to_be_checked()
            expect(page.locator("#eyeGroupInpatient")).to_be_checked()
            expect(page.locator("#eyeAllSurgeries")).not_to_be_checked()
            page.locator("#eyeProgressScans").scroll_into_view_if_needed()
            assert page.locator("#eyeFileOptions").evaluate("el=>el.scrollWidth <= el.clientWidth + 1")
            screenshot("extended-narrow")
            page.set_viewport_size({"width": 1480, "height": 920})
            page.locator("#eyeSelectAll").uncheck()
            expect(page.locator("#eyeFileOptions [data-option]:checked")).to_have_count(7)
            expect(page.locator("#toolStart")).to_be_enabled()
            page.locator("#eyeOrderNonEyeText").uncheck()
            expect(page.locator("#eyeGroupNonEyeOrders")).to_have_js_property("indeterminate", True)
            expect(page.locator("#eyeOrderNonEyeFiles")).to_be_checked()
            expect(page.locator("#eyeSelectExtended")).to_have_js_property("indeterminate", True)
            page.locator("#eyeGroupInpatient").uncheck()
            page.locator("#eyeDischargeScans").check()
            expect(page.locator("#eyeInpatientVisits")).not_to_be_checked()
            expect(page.locator("#eyeGroupInpatient")).to_have_js_property("indeterminate", True)
            expect(page.locator("#eyeNonEyeNumeric")).to_be_checked()
            page.locator("#eyeSelectExtended").check()
            page.locator("#eyeSelectExtended").uncheck()
            expect(page.locator("#toolStart")).to_be_disabled()
            page.locator("#eyeGroupPatient").check()
            expect(page.locator("#eyeScans")).to_be_checked()
            page.locator("#eyeProfile").uncheck()
            expect(page.locator("#eyeGroupPatient")).to_have_js_property("indeterminate", True)
            page.locator("#eyeRowVisualField").check()
            expect(page.locator("#eyeOrderVisualFieldText")).to_be_checked()
            expect(page.locator("#eyeOrderVisualFieldFiles")).to_be_checked()
            expect(page.locator("#eyeRowOct")).not_to_be_checked()
            expect(page.locator("#eyeGroupOrders")).to_have_js_property("indeterminate", True)
            page.locator("#eyeGroupOrders").check()
            expect(page.locator("#eyeColumnText")).to_be_checked()
            page.locator("#eyeSurgeryFiles").check()
            expect(page.locator("#eyeSurgeries")).to_be_checked()
            page.locator("#eyeSurgeries").uncheck()
            expect(page.locator("#eyeSurgeryFiles")).not_to_be_checked()
            page.locator("#eyeSelectAll").check()
            page.locator("#eyeColumnFiles").uncheck()
            page.locator("#eyeOrderOctFiles").check()
            page.locator("#eyeOrderVisualFieldText").uncheck()
            expect(page.locator("#eyeRowOct")).to_be_checked()
            expect(page.locator("#eyeRowVisualField")).not_to_be_checked()
            expect(page.locator("#eyeRowFag")).to_have_js_property("indeterminate", True)
            expect(page.locator("#eyeAllSurgeries")).not_to_be_checked()
            expect(page.locator("#eyeSelectExtended")).not_to_be_checked()
            page.locator("#eyeOrderNonEyeText").check()
            page.locator("#eyeGroupInpatient").check()
            page.locator("#eyeDischargeScans").uncheck()
            expect(page.locator("#eyeOrderNonEyeFiles")).not_to_be_checked()
            expect(page.locator("#eyeSelectExtended")).to_have_js_property("indeterminate", True)
            screenshot("source")
            page.locator("#eyeAllSurgeries").check()
            with page.expect_request("**/sets/save") as saving:
                page.locator("#toolStart").click()
            assert saving.value.post_data_json["mrns"].splitlines() == [FIRST, SECOND]
            expect(find("#batch-action")).to_have_text("暫停")
            expect(find("#download")).to_be_disabled()
            launcher = page.locator("#utilityButton")
            expect(launcher).to_be_visible()
            expect(launcher).to_have_attribute("aria-label", re.compile("眼科資料打包"))
            screenshot("running")
            find("#batch-action").click()
            expect(find("#batch-action")).to_have_text("繼續抓取", timeout=15000)
            page.locator('[data-page="library"]').click()
            expect(page.locator("#moduleFrame")).to_be_hidden()
            pause = page.locator('#utilityNotices [data-source="progress"] span').filter(has_text="眼科資料打包已暫停")
            expect(pause).to_have_text("眼科資料打包已暫停", timeout=15000)
            entry.click()
            expect(page.locator("#moduleFrame")).to_be_visible()
            expect(find("#batch-action")).to_have_text("繼續抓取")
            open_task()
            expect(find("#batch-action")).to_have_text("繼續抓取")
            find("#batch-action").click()
            expect(find("#batch-action")).to_have_text("重試缺漏", timeout=30000)
            expect(find("#partial")).to_have_text("1 位")
            expect(find("#gaps li")).to_have_text("手術 PDF · PDF 格式異常（1 項）")
            screenshot("partial")
            find("#download").click()
            expect(find("#scope-info")).to_contain_text("其中 1 位尚未完成或有缺漏")
            page.keyboard.press("Escape")
            find("#batch-action").click()
            check_batch()
            screenshot("complete")
            find("#coverage summary").click()
            expect(find("#breakdown")).to_contain_text("未選取")
            expect(find("#breakdown")).to_contain_text("全科手術")
            expect(find("#breakdown")).to_contain_text("眼底攝影")
            expect(find("#breakdown")).to_contain_text("未選附件")
            expect(find("#breakdown")).to_contain_text("8 次")
            expect(find("#breakdown")).to_contain_text("其他醫囑")
            expect(find('#breakdown dt:has-text("住院就診清單") + dd')).to_have_text("1 次")
            for title in ("住院／入院病歷 PDF", "病程紀錄 PDF"):
                expect(find(f'#breakdown dt:has-text("{title}") + dd')).to_contain_text("1 份")
            expect(find("#breakdown")).not_to_contain_text("出院病歷")
            find("#coverage summary").click()
            lookups = [v.get("batch_tool") for v in calls if v.get("kind") == "resolve"]
            assert lookups == ["eyeExport", "eyeExport", None]
            assert [v["order_fundus_files"] for v in calls if v.get("kind") == "eye_export"] == [False]
            check_extended(next(v for v in calls if v.get("kind") == "eye_export"))
            find("#download").click()
            expect(find("#download-dialog")).to_be_visible()
            expect(find("#download-dialog #utilityDock")).to_be_hidden()
            expect(find("#zipOrderFundusFiles")).to_be_hidden()
            expect(find("#zipRowVisualField")).to_be_hidden()
            expect(find("#zipRowOct")).to_be_checked()
            find("#zipColumnText").uncheck()
            expect(find("#zipRowOct")).to_have_js_property("indeterminate", True)
            expect(find("#zipOrderOctFiles")).to_be_checked()
            find("#zipColumnText").check()
            expect(find("#zipOrderVisualFieldText")).not_to_be_checked()
            expect(find("#zipSelectExtended")).to_be_checked()
            for selector in ("#zipOrderNonEyeFiles", "#zipDischargeScans", "#zipNonEyeNumeric"):
                expect(find(selector)).to_be_disabled()
                expect(find(selector)).to_be_hidden()
            expect(find("#confirm-download")).to_be_in_viewport(ratio=.98)
            screenshot("download-options")
            expect(find("#zipAllSurgeries")).to_be_checked()
            expect(find("#scope-info")).to_contain_text("整批 2 位")
            expect(find("#privacy")).to_contain_text("未加密")
            expect(find("#contacts")).not_to_be_checked()
            find("#contacts").check()
            find("#zipSelectAll").uncheck()
            expect(find("#contacts")).not_to_be_checked()
            expect(find("#contacts")).to_be_disabled()
            expect(find("#zipAllSurgeries")).not_to_be_checked()
            expect(find("#confirm-download")).to_be_enabled()
            find("#zipSelectExtended").uncheck()
            expect(find("#confirm-download")).to_be_disabled()
            find("#zipGroupInpatient").check()
            expect(find("#zipDischargeScans")).not_to_be_checked()
            expect(find("#zipSelectExtended")).to_have_js_property("indeterminate", True)
            find("#zipSelectExtended").check()
            expect(find("#download-options [data-option]:checked")).to_have_count(len(REQUESTED))
            find("#zipGroupInpatient").uncheck()
            with page.expect_download() as other_orders:
                find("#confirm-download").click()
            with ZipFile(other_orders.value.path()) as output:
                index = json.loads(output.read("manifest.json"))
                assert [k for k, enabled in index["options"].items() if enabled] == ["order_non_eye_text"]
                for item in index["patients"]:
                    record = json.loads(output.read(item["path"]))
                    assert not record["visits"] and not item["files"] and "profile" not in record
                    assert any(order["name"] == "HbA1c" for order in record["orders"])
            find("#download").click()
            find("#zipSelectAll").uncheck()
            find("#zipSelectExtended").uncheck()
            find("#zipNumeric").check()
            with page.expect_download() as subset:
                find("#confirm-download").click()
            with ZipFile(subset.value.path()) as output:
                index = json.loads(output.read("manifest.json"))
                assert [k for k, enabled in index["options"].items() if enabled] == ["numeric"]
                for item in index["patients"]:
                    record = json.loads(output.read(item["path"]))
                    assert item["files"] == 0 and "profile" not in record
                    assert all("numeric" in v and "soap" not in v for v in record["visits"])
            find("#download").click()
            expect(find("#zipSelectAll")).to_be_checked()
            find("#contacts").check()
            page.keyboard.press("Escape")
            expect(find("#download-dialog")).to_be_hidden()
            find("#download").click()
            expect(find("#contacts")).not_to_be_checked()
            check_zip()
            page.set_viewport_size({"width": 430, "height": 810})
            assert find("body").evaluate("b => b.scrollWidth <= b.clientWidth + 1")
            page.locator("#sidebarCollapse").click()
            page.evaluate("scrollTo(0,0)")
            screenshot("narrow")
            find("#download").click()
            expect(find("#download-dialog #utilityDock")).to_be_hidden()
            assert find("#download-dialog").evaluate("d=>d.scrollWidth <= d.clientWidth+1 && d.offsetWidth <= innerWidth")
            expect(find("#download-dialog")).to_have_js_property("scrollTop", 0)
            expect(find("#scope-info")).to_contain_text("整批 2 位")
            screenshot("narrow-download")
            find("#zipProgressScans").scroll_into_view_if_needed()
            expect(find("#zipInpatientVisits")).to_be_checked()
            screenshot("narrow-extended-download")
            check_zip()
            page.locator("#sidebarExpand").click()
            page.set_viewport_size({"width": 1480, "height": 920})
            open_task()
            check_batch()
            assert len([v for v in calls if v.get("kind") == "eye_export"]) == 1
            assert not errors, errors
        except Exception:
            screenshot("failed")
            print(errors, file=sys.stderr)
            print(page.locator("body").inner_text()[-900:], file=sys.stderr)
            if page.locator("#moduleFrame").is_visible():
                print(find("body").inner_text(timeout=2000)[:900], file=sys.stderr)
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
    from test_eye_export import BODY, EyeSDK
    from vghks_sdk.core.errors import RequestError
    from vghks_sdk.models import (
        BinaryAsset,
        ClinicalOrder,
        PatientSurgeryRecord,
        PdfAttachmentRef,
        ScannedRecord,
        VisitCase,
    )

    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.settings import Settings

    class RetryEyeSDK(EyeSDK):
        invalid_pdf = True

        def visits(self, mrn):
            rows = super().visits(mrn)
            if mrn == FIRST:
                rows.append(VisitCase(mrn, date(2025, 2, 3), "A", "IPD1", "20", "內科"))
            return rows

        def order_history(self, mrn, options, *, verified_cases=()):
            rows = super().order_history(mrn, options, verified_cases=verified_cases)
            return [*rows, ClinicalOrder(mrn, "OTHER", "O", "HbA1c", "2025-02-04")]

        def upload_history(self, mrn):
            history = super().upload_history(mrn)
            if mrn != FIRST:
                return history
            rows = tuple(ScannedRecord("RECORD", PdfAttachmentRef(mrn, f"//HFS01_1A0/EMRU/{mrn}/{key}.pdf"),
                                       category_label=label, section_label="病歷類別", record_date=date(2025, 2, 3))
                         for key, label in SCAN_LABELS.items())
            return replace(history, scanned_records=rows)

        def download_pdf(self, reference):
            return BinaryAsset(BODY.replace(b"note", Path(reference.file_path).name.encode()), "application/pdf")

        def surgery_history(self, mrn, options):
            if mrn != FIRST:
                return []
            note = PdfAttachmentRef(mrn, f"//HFS01_1A0/OPG/{mrn}/REQ/note.pdf")
            return [PatientSurgeryRecord(mrn, "2025-01-01", "白內障手術", True, surgery_record_refs=(note,))]

        def surgery_note(self, reference):
            if RetryEyeSDK.invalid_pdf:
                RetryEyeSDK.invalid_pdf = False
                return BinaryAsset(BODY + b"\ntrailing data", "application/pdf")
            return BinaryAsset(BODY, "application/pdf")

    def run(tmp, readonly):
        release = threading.Event()
        app = BotApplication(Settings(), Path(tmp), RetryEyeSDK, read_only=readonly)
        try:
            if not readonly:
                key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
                work = app.workspace(key)
                stop = work.review.stop
                profile = work.review.profile

                def lookup(mrn, **options):
                    if mrn == "000099":
                        raise RequestError("synthetic throttle", status_code=429, category="HTTP", retry_safe=True)
                    if mrn == "123456":
                        raise ValueError("查無此合成病人。")
                    return profile(mrn, **options)

                def pause(task_id):
                    result = stop(task_id)
                    release.set()
                    return result

                work.review.stop = pause
                work.review.profile = lookup
                EyeSDK.on_soap = lambda case: release.wait(20)
            with BotServer(0, app) as server:
                thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                thread.start()
                try:
                    cmd = [args.browser_python, "-X", "utf8", "-B", __file__, "--browser"]
                    if args.preview_dir:
                        cmd.extend(["--preview-dir", str(args.preview_dir)])
                    subprocess.run(cmd, check=True, input=json.dumps([server.origin, app.launch_token, readonly]),
                                   text=True, timeout=100)
                finally:
                    release.set()
                    server.shutdown()
                    thread.join(5)
        finally:
            EyeSDK.on_soap = None
            app.close()

    with TemporaryDirectory() as tmp:
        run(tmp, False)
        run(tmp, True)
    print("Eye archive shell, pause, aggregate progress, whole ZIP, narrow and read-only checks passed.")


if __name__ == "__main__":
    main()
