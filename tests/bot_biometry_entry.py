"""Exercise cataract PDF extraction and review in the real shell with synthetic data only.

    python -B tests/bot_biometry_entry.py [--browser-python python] [--preview-dir output]
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import threading
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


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


def check_review(page, preview):
    from playwright.sync_api import expect

    expect(page.locator("#manualMembers input")).to_have_count(2, timeout=10000)
    page.locator('[data-use-tool="cataract"]').click()
    page.locator("#toolStart").click()
    frame = page.frame_locator("#cataractFrame")
    frame.get_by_role("button", name="數值+醫囑報告", exact=True).click()
    orders = frame.locator(".cataract-order-row")
    expect(orders).to_have_count(2)
    orders.first.click()
    # Keep the synthetic export off the system clipboard.
    frame.locator("body").evaluate("""() => Object.defineProperty(navigator, "clipboard", {
        configurable:true, value:{writeText: async text => {window.copiedJson = JSON.parse(text);}}})""")
    frame.get_by_role("button", name="擷取PDF", exact=True).click()
    dialog = frame.locator("dialog.cataract-biometry-workspace[open]")
    field = dialog.get_by_label("OD AL 眼軸長 (mm)", exact=True)
    image = dialog.locator(".cataract-biometry-source-preview img")
    marker = dialog.locator(".cataract-biometry-highlight")
    copy = dialog.get_by_role("button", name="複製 JSON", exact=True)
    expect(field).to_have_value("23.62", timeout=15000)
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
    assert document["data"]["eyes"]["OD"]["al"]["candidate_value"] == 23.65
    assert document["parsed_data"]["eyes"]["OD"]["al"]["candidate_value"] == 23.62
    assert document["data"]["iol_calculations"][0]["lens_model"] == "SYNTHETIC-LENS"
    dialog.get_by_label("JSON 輸出範圍").select_option("biometry")
    copy.click()
    bio = dialog.evaluate("() => window.copiedJson")
    assert bio["category"] == "biometry" and "iol_calculations" not in bio["documents"][0]["data"]
    dialog.get_by_label("JSON 輸出範圍").select_option("all")
    dialog.get_by_role("button", name="水晶體度數結果", exact=True).click()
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
    dialog.get_by_role("button", name="眼科生物測量", exact=True).click()
    expect(field).to_have_value("23.65")
    field.click()
    expect(source_page).to_have_value("1")
    expect(marker).to_be_visible()
    dialog.get_by_role("button", name="關閉", exact=True).click()

    frame.get_by_role("button", name="擷取眼科測量", exact=True).click()
    dialog.get_by_role("button", name="重新選擇 PDF", exact=True).click()
    dialog.get_by_label("擷取範圍").select_option("all")
    dialog.get_by_role("button", name="開始背景擷取").click()
    expect(dialog.get_by_label("核對檔案").locator("option")).to_have_count(2, timeout=15000)
    expect(field).to_have_value("23.65")
    dialog.get_by_role("button", name="下一份", exact=True).click()
    expect(field).to_have_value("24.52")
    expect(image).to_be_visible()
    for width, height in ((1440, 900), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        page.locator("#cataractFrame").evaluate("frame => frame.scrollIntoView({block:'start'})")
        field.click()
        expect(marker).to_be_in_viewport(ratio=.95)
        expect(field).to_be_in_viewport(ratio=.95)
        expect(copy).to_be_in_viewport(ratio=.95)
        if preview:
            page.screenshot(path=preview / f"biometry-{width}.png", animations="disabled")
        assert dialog.evaluate("""el => el.scrollWidth <= el.clientWidth + 1 &&
            el.offsetWidth <= innerWidth + 1 && el.offsetHeight <= innerHeight + 1""")
    dialog.get_by_role("button", name="上一份", exact=True).click()
    expect(field).to_have_value("23.65")
    dialog.get_by_role("button", name="關閉", exact=True).click()
    expect(dialog).to_have_count(0)
    page.set_viewport_size({"width": 1440, "height": 900})
    frame.get_by_role("button", name="SOAP+掃描病歷", exact=True).click()
    frame.locator("button[data-scan-reference]").click()
    scan = frame.locator(".cataract-scans-preview")
    scan.get_by_role("checkbox", name="第 2 頁").check()
    scan.get_by_label("擷取內容").select_option("biometry")
    scan.get_by_role("button", name="擷取PDF", exact=True).click()
    expect(field).to_have_value("25.72")
    field.click()
    expect(source_page).to_have_value("2")
    expect(marker).to_be_visible()
    expect(dialog.get_by_label("JSON 輸出範圍")).to_have_value("biometry")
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
            with BotServer(0, app) as server:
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
