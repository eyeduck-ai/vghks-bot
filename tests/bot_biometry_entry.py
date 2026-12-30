"""Exercise cataract PDF extraction and review in the real shell with synthetic data only.

    python -B tests/bot_biometry_entry.py [--browser-python python] [--preview-dir output]
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import threading
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from bot_dialog_entry import click_backdrop, synthetic_progress


def prepare(app):
    import pypdfium2 as pdfium
    from test_cataract_reads import seed_patients
    from vghks_sdk.models import BinaryAsset, PdfAttachmentRef, ScannedRecord

    from vghks_bot.analysis_fetch import clean
    from vghks_bot.scanned_records import scan_id
    from vghks_bot.selftest_biometry import synthetic_biometry_pdf

    key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
    work = app.workspace(key)
    seed_patients(work, count=2, order_count=2)
    profiles = [{"mrn": f"TEST{i:03}", "name": f"合成病人{i}"} for i in (1, 2)]
    for member in profiles:
        work.review.db.save("profile", {**member, "id": member["mrn"], "status": "resolved"})
    work.review.db.save("draft", {"id": "current", "manual": profiles})
    store = work.analysis.store
    scan = PdfAttachmentRef("TEST001", "//HFS01_1A0/EMRU/TEST001/biometry.pdf")
    records = clean([ScannedRecord(None, scan, category_label="門診-記錄-眼科紀錄")])
    store.save_step("TEST001", "scans-history", "scan_index", {"schema": 2, "records": records}, work.username)
    store.save_asset("TEST001", f"scan-asset:{scan_id(scan)}",
                     BinaryAsset(synthetic_biometry_pdf("26.81", "25.72"), "application/pdf"), work.username)
    orders = sorted(work.analysis.cataract_orders("TEST001"), key=lambda row: row["date"], reverse=True)
    for order, length in zip(orders, ("23.62", "24.52"), strict=True):
        # Repeated measurements are on both pages, the IOL table only on the second.
        with (pdfium.PdfDocument(synthetic_biometry_pdf(length)) as first,
              pdfium.PdfDocument(synthetic_biometry_pdf(length, include_iol=True)) as second,
              pdfium.PdfDocument.new() as pdf, BytesIO() as output):
            pdf.import_pages(first)
            pdf.import_pages(second)
            pdf.save(output)
            content = output.getvalue()
        asset = store.save_asset("TEST001", "synthetic-pdf:" + order["id"],
                                 BinaryAsset(content, "application/pdf"), work.username)
        store.save_step("TEST001", "collected-order:" + order["id"], "order_report",
                        {"name": order["name"], "status": "complete", "assets": [asset]}, work.username)


@contextmanager
def pending_scan():
    """Keep the synthetic scan in progress across two real status polls."""
    from vghks_bot import biometry
    from vghks_bot.cataract_biometry import CataractBiometry

    release = threading.Event()
    extract, status = biometry.extract_for_review, CataractBiometry._status

    def read_status(service, scope, job_id):
        result = status(service, scope, job_id)
        if scope[2] == "scans" and result.get("elapsed_ms", 0) >= 2500:
            release.set()
        return result

    def parse(pdf, pages, category):
        if pages == [2]:
            assert release.wait(15)
        return extract(pdf, pages, category)

    with patch.object(biometry, "extract_for_review", parse), patch.object(CataractBiometry, "_status", read_status):
        try:
            yield
        finally:
            release.set()


def check_review_backdrop(page, dialog, image, field):
    """The first outside click belongs to the dock, the next to the PDF dialog."""
    from playwright.sync_api import expect

    with synthetic_progress(page):
        launcher, panel = dialog.locator("#utilityButton"), dialog.locator("#utilityPanel")
        launcher.click()
        expect(panel).to_be_visible()
        image.click()
        expect(panel).to_be_hidden()
        expect(dialog).to_be_visible()
        expect(field).to_have_value("23.65")

        launcher.click()
        expect(panel).to_be_visible()
        click_backdrop(page, dialog, "#cataractFrame")
        expect(panel).to_be_hidden()
        expect(dialog).to_be_visible()
        expect(field).to_have_value("23.65")
        click_backdrop(page, dialog, "#cataractFrame")
        expect(dialog).to_have_count(0)


def check_review(page, preview):
    from playwright.sync_api import expect

    expect(page.locator("#manualMembers input")).to_have_count(2, timeout=10000)
    page.locator('[data-use-tool="cataract"]').click()
    page.locator("#toolStart").click()
    frame = page.frame_locator("#cataractFrame")
    frame.get_by_role("button", name="數值+醫囑報告", exact=True).click()
    orders = frame.locator(".cataract-order-row")
    expect(orders).to_have_count(2)
    calls = []
    page.on("request", lambda req: calls.append(req.post_data_json["action"]) if
            req.method == "POST" and req.url.endswith("/cataract/biometry") else None)
    orders.first.click()
    # Keep the synthetic export off the system clipboard.
    frame.locator("body").evaluate("""() => Object.defineProperty(navigator, "clipboard", {
        configurable:true, value:{writeText: async text => {window.copiedJson = JSON.parse(text);}}})""")
    single = frame.get_by_role("button", name="數據擷取", exact=True)
    expect(single).to_be_enabled()
    expect(frame.locator(".cataract-pdf-extraction input")).to_have_count(0)
    assert "pages" not in calls
    single.click()
    dialog = frame.locator("dialog.cataract-biometry-workspace[open]")
    expect(dialog.get_by_label("整份 PDF", exact=True)).to_be_checked()
    expect(dialog.get_by_label("擷取範圍")).to_be_hidden()
    expect(dialog.get_by_role("checkbox", name="第 2 頁")).not_to_be_checked()
    assert calls.count("pages") == 1 and "start" not in calls
    if preview:
        page.screenshot(path=preview / "biometry-selection-1440.png", animations="disabled")
    start = dialog.get_by_role("button", name="開始背景擷取")
    start.click()
    field = dialog.get_by_label("OD AL 眼軸長 (mm)", exact=True)
    image = dialog.locator(".cataract-biometry-source-preview img")
    marker = dialog.locator(".cataract-biometry-highlight")
    copy = dialog.get_by_role("button", name="複製 JSON", exact=True)
    expect(field).to_have_value("23.62", timeout=15000)
    mismatch = dialog.locator(".cataract-biometry-identity")
    expect(mismatch).to_contain_text(re.compile("病歷號不符.*SYNTHETIC.*TEST001"))
    expect(image).to_be_visible()
    field.click()
    expect(marker).to_be_visible()
    source_page = dialog.get_by_label("來源頁碼")
    expect(source_page).to_have_value("1")
    left = dialog.get_by_label("OS AL 眼軸長 (mm)", exact=True)
    left.focus()
    assert marker.evaluate("el => parseFloat(el.style.left) > 50")
    field.focus()
    assert marker.evaluate("el => parseFloat(el.style.left) < 50")
    expect(copy).to_be_enabled()
    expect(dialog.get_by_role("checkbox", name="已核對這份文件的擷取資料")).to_have_count(0)
    field.fill("23.65")
    copy.click()
    exported = dialog.evaluate("() => window.copiedJson")
    assert exported["schema_version"] == 1 and len(exported["documents"]) == 1
    document = exported["documents"][0]
    assert document["data"]["patient_id"]["candidate_value"] == "TEST001"
    assert document["parsed_data"]["patient_id"]["candidate_value"] == "SYNTHETIC"
    assert document["data"]["eyes"]["OD"]["al"]["candidate_value"] == 23.65
    assert document["parsed_data"]["eyes"]["OD"]["al"]["candidate_value"] == 23.62
    assert document["data"]["iol_calculations"][0]["lens_model"] == "SYNTHETIC-LENS"
    dialog.get_by_label("JSON 輸出範圍").select_option("biometry")
    copy.click()
    bio = dialog.evaluate("() => window.copiedJson")
    assert bio["category"] == "biometry" and "iol_calculations" not in bio["documents"][0]["data"]
    dialog.get_by_label("JSON 輸出範圍").select_option("all")
    dialog.get_by_role("button", name="IOL data", exact=True).click()
    power = dialog.get_by_label("第 1 列 水晶體度數 (D)", exact=True)
    expect(power).to_have_value("20.5")
    power.click()
    expect(source_page).to_have_value("2")
    expect(image).to_have_attribute("alt", re.compile("第 2 頁"))
    expect(marker).to_be_in_viewport(ratio=.95)
    dialog.get_by_role("button", name="放大報告").click()
    expect(dialog.get_by_role("button", name="符合欄寬")).to_have_text("125%")
    expect(marker).to_be_in_viewport(ratio=.95)
    if preview:
        page.screenshot(path=preview / "biometry-iol-1440.png", animations="disabled")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(orders.first).to_have_attribute("aria-current", "true")
    frame.get_by_role("button", name="查看核對結果", exact=True).click()
    dialog.get_by_role("button", name="biometry", exact=True).click()
    expect(field).to_have_value("23.65")
    field.click()
    expect(source_page).to_have_value("1")
    expect(marker).to_be_visible()
    check_review_backdrop(page, dialog, image, field)

    frame.get_by_role("button", name="批次數據擷取", exact=True).click()
    expect(dialog.get_by_label("擷取範圍")).to_have_value("selected")
    expect(start).to_be_disabled()
    dialog.get_by_role("button", name=re.compile("指定頁面")).last.click()
    dialog.get_by_role("checkbox", name="第 1 頁").check()
    expect(start).to_be_enabled()
    if preview:
        page.screenshot(path=preview / "biometry-batch-1440.png", animations="disabled")
    dialog.get_by_label("擷取範圍").select_option("all")
    start.click()
    expect(dialog.get_by_label("核對檔案").locator("option")).to_have_count(2, timeout=15000)
    expect(field).to_have_value("23.65")
    dialog.get_by_role("button", name="下一份", exact=True).click()
    expect(field).to_have_value("24.52")
    expect(mismatch).to_contain_text("第 2 份病歷號不符")
    copy.click()
    batch = dialog.evaluate("() => window.copiedJson.documents")
    assert [row["data"]["patient_id"]["candidate_value"] for row in batch] == ["TEST001", "TEST001"]
    expect(image).to_be_visible()
    for width, height in ((1440, 900), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        page.locator("#cataractFrame").evaluate("frame => frame.scrollIntoView({block:'start'})")
        field.click()
        expect(marker).to_be_in_viewport(ratio=.95)
        expect(field).to_be_in_viewport(ratio=.95)
        expect(copy).to_be_in_viewport(ratio=.95)
        expect(mismatch).to_be_in_viewport(ratio=.95)
        if preview:
            page.screenshot(path=preview / f"biometry-{width}.png", animations="disabled")
        assert dialog.evaluate("""el => el.scrollWidth <= el.clientWidth + 1 &&
            el.offsetWidth <= innerWidth + 1 && el.offsetHeight <= innerHeight + 1""")
    dialog.get_by_role("button", name="上一份", exact=True).click()
    expect(field).to_have_value("23.65")
    dialog.get_by_role("button", name="關閉", exact=True).click()
    expect(dialog).to_have_count(0)
    page.set_viewport_size({"width": 1440, "height": 900})
    calls.clear()
    frame.get_by_role("button", name="SOAP+掃描病歷", exact=True).click()
    frame.locator("button[data-scan-reference]").click()
    scan = frame.locator(".cataract-scans-preview")
    expect(scan.get_by_role("button", name="數據擷取", exact=True)).to_be_enabled()
    assert "pages" not in calls
    scan.get_by_role("button", name="數據擷取", exact=True).click()
    expect(dialog.get_by_label("整份 PDF", exact=True)).to_be_checked()
    dialog.get_by_role("checkbox", name="第 2 頁").check()
    expect(dialog.get_by_label("整份 PDF", exact=True)).not_to_be_checked()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#cataractFrame").evaluate("frame => frame.scrollIntoView({block:'start'})")
    expect(start).to_be_in_viewport(ratio=.95)
    if preview:
        page.screenshot(path=preview / "biometry-selection-390.png", animations="disabled")
    start.click()
    running = dialog.locator(".cataract-biometry-job-status")
    expect(running).to_contain_text("第 1 / 1 份 PDF · 第 2 頁")
    elapsed = dialog.locator(".clinical-loading-elapsed")
    expect(elapsed).to_have_text(re.compile(r"^[1-9]\d* 秒$"))
    page.keyboard.press("Escape")
    scan.get_by_role("button", name="查看擷取進度").click()
    expect(elapsed).to_have_text(re.compile(r"^[1-9]\d* 秒$"))
    assert calls.count("pages") == calls.count("start") == 1
    if preview:
        page.screenshot(path=preview / "biometry-progress-390.png", animations="disabled")
    page.set_viewport_size({"width": 1440, "height": 900})
    expect(field).to_have_value("25.72")
    copy.click()
    assert dialog.evaluate("() => window.copiedJson.documents[0].data.patient_id.candidate_value") == "TEST001"
    field.click()
    expect(source_page).to_have_value("2")
    expect(marker).to_be_visible()
    expect(dialog.get_by_label("JSON 輸出範圍")).to_have_value("all")
    dialog.get_by_role("button", name="關閉", exact=True).click()
    frame.get_by_role("button", name="數值+醫囑報告", exact=True).click()
    frame.locator('button[data-patient-mrn="TEST002"]').click()
    expect(frame.locator(".cataract-result-heading")).to_contain_text("TEST002")
    expect(dialog).to_have_count(0)
    frame.locator('button[data-patient-mrn="TEST001"]').click()
    expect(frame.locator(".cataract-result-heading")).to_contain_text("TEST001")
    expect(orders.first).to_have_attribute("aria-current", "true")
    frame.locator('input[data-handoff-mrn="TEST002"]').check()
    frame.locator("#analysisHandoffSelected").click()
    page.locator("#handoffModule").select_option("glaucoma")
    with page.expect_response("**/tools/handoff") as saved:
        page.locator("#handoffAdd").click()
    assert saved.value.ok and saved.value.request.post_data_json["mrns"] == ["TEST002"]
    expect(frame.locator(".cataract-result-heading")).to_contain_text("TEST001")


def browser_test(preview):
    from playwright.sync_api import sync_playwright

    url = sys.stdin.read().strip()
    assert urlsplit(url).hostname == "127.0.0.1"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page(service_workers="block", viewport={"width": 1440, "height": 900})
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(
                url.split("#")[0]) else route.abort())
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(8000)
            page.goto(url)
            try:
                check_review(page, preview)
            except Exception:
                if preview:
                    page.screenshot(path=preview / "biometry-failure.png", animations="disabled")
                if errors:
                    print(errors, file=sys.stderr)
                raise
            assert not errors, errors
        finally:
            browser.close()
    print("PASS: cataract PDF review, source location, JSON, batch, narrow screen, switching and handoff")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--preview-dir", type=Path)
    args = parser.parse_args()
    if args.browser:
        return browser_test(args.preview_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.selftest_bot import BotSyntheticSDK
    from vghks_bot.settings import Settings

    with TemporaryDirectory() as tmp:
        app = BotApplication(Settings(), Path(tmp), BotSyntheticSDK)
        try:
            prepare(app)
            with BotServer(0, app) as server, pending_scan():
                worker = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                worker.start()
                try:
                    cmd = [args.browser_python, "-B", __file__, "--browser"]
                    if args.preview_dir:
                        args.preview_dir.mkdir(parents=True, exist_ok=True)
                        cmd.extend(["--preview-dir", str(args.preview_dir)])
                    subprocess.run(cmd, check=True, input=server.origin + "/#" + app.launch_token,
                                   text=True, timeout=75)
                finally:
                    server.shutdown()
                    worker.join(5)
        finally:
            app.close()


if __name__ == "__main__":
    main()
