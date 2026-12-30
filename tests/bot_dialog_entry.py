"""Exercise report dialogs in the real shell with a local SDK and generated attachments."""
import argparse
import io
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit


@contextmanager
def synthetic_progress(page):
    pending = page.evaluate_handle("() => window.JobProgress.pending(null, '合成進度')")
    try:
        yield
    finally:
        pending.evaluate("item => item.remove()")
        pending.dispose()


def click_backdrop(page, dialog, frame=None, *, touch=False):
    """The left edge of a child document need not match that of the shell."""
    left = page.locator(frame).bounding_box()["x"] if frame else 0
    box = dialog.bounding_box()
    assert box["x"] - left > 2, "the report must leave an accessible backdrop"
    hit = page.touchscreen.tap if touch else page.mouse.click
    hit((left + box["x"]) / 2, box["y"] + box["height"] / 2)


def point_at_file(page, file, touch):
    """Hit the actual file rather than the surrounding gallery or the floating panel."""
    point = file.evaluate("""file => {
        const box = file.getBoundingClientRect();
        const viewport = file.closest(".report-gallery-viewport").getBoundingClientRect();
        const left = Math.max(0, box.left, viewport.left), top = Math.max(0, box.top, viewport.top);
        const right = Math.min(innerWidth, box.right, viewport.right);
        const bottom = Math.min(innerHeight, box.bottom, viewport.bottom);
        // Stay below the native PDF toolbar and prefer the middle of the page.
        const inset = file.tagName === "IFRAME" ? 64 : 12;
        for (let y = Math.ceil(top) + inset; y < bottom - 8; y += 24) {
            for (const ratio of [.5, .25, .75, .1, .9]) {
                const x = Math.round(left + (right - left) * ratio);
                if (document.elementFromPoint(x, y) === file) return [x, y];
            }
        }
    }""")
    assert point, "the open panel left no exposed report content"
    (page.touchscreen.tap if touch else page.mouse.click)(*point)


def check_dialogs(page, touch, screenshot):
    from playwright.sync_api import expect

    def click(control):
        if touch:
            control.tap()
        else:
            control.click()

    dialog = page.locator("#dataDialog")
    title = dialog.locator("#dataTitle")
    icon = page.locator("#utilityButton")
    shortcut = page.locator("#utilityCompare")
    panel = page.locator("#utilityPanel")
    viewport = dialog.locator(".report-gallery-viewport")
    history = page.locator("#reviewDetail")
    expect(page.locator("#manualMembers input")).to_have_count(1)
    click(page.locator("#useTools"))
    click(page.locator("#toolStart"))
    expect(history.locator(".soap-record").first).to_be_visible(timeout=15000)
    click(history.get_by_role("button", name="歷年醫囑清單", exact=True).first)
    expect(title).to_have_text("歷年醫囑清單")
    inspect = dialog.get_by_role("button", name="查看內容", exact=True)
    expect(inspect).to_be_visible(timeout=30000)
    with page.expect_response(lambda response: response.headers.get("content-type", "").startswith("application/pdf"),
                              timeout=30000) as received:
        click(inspect)
    assert received.value.ok
    expect(title).to_have_text("醫囑報告內容")
    expect(dialog.locator(".report-gallery-rail [data-status=ready]")).to_have_count(2, timeout=15000)
    expect(dialog.locator(".clinical-loading")).to_have_count(0, timeout=15000)
    # The narrow reader lays the thumbnail row above the document. Its height
    # only settles once the image replaces the placeholder.
    dialog.locator(".report-gallery-thumbnail img").first.evaluate("img => img.decode()")
    pdf = viewport.locator("iframe.report-gallery-original")
    expect(pdf).to_be_visible()
    original = viewport.bounding_box()

    # Keep one synthetic progress item present even after the real download ends.
    page.evaluate("""() => window.JobProgress.publish({
        id:"synthetic-dialog",kind:"review",status:"running",progress:{done:1,total:4,unit:"位"}
    })""")
    expect(dialog.locator("#utilityButton")).to_be_in_viewport(ratio=.98)
    click(icon)
    expect(panel).to_be_in_viewport(ratio=.98)
    assert viewport.bounding_box() == original, (original, viewport.bounding_box())
    screenshot("pdf")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(pdf).to_be_visible()
    assert viewport.bounding_box() == original, (original, viewport.bounding_box())

    def check_file(file):
        expect(file).to_be_visible()
        click(icon)
        expect(panel).to_be_visible()
        point_at_file(page, file, touch)
        expect(panel).to_be_hidden()
        expect(file).to_be_visible()

    check_file(pdf)
    click(dialog.get_by_role("button", name="附件 2", exact=True))
    image = viewport.locator("img.report-gallery-original")
    image.evaluate("img => img.decode()")
    check_file(image)

    # Add both formats only after testing outside taps. The comparison controls
    # can occupy the visible part of a short image on a phone.
    check = dialog.locator(".attachment-compare input")
    expect(shortcut).to_be_hidden()
    click(check)
    expect(check).to_be_checked()
    expect(shortcut).to_be_in_viewport(ratio=.98)
    expect(shortcut).to_have_accessible_name("查看比較，已選 1 份檔案")
    click(dialog.get_by_role("button", name="附件 1", exact=True))
    expect(pdf).to_be_visible()
    click(check)
    expect(check).to_be_checked()
    expect(shortcut).to_have_accessible_name("查看比較，已選 2 份檔案")
    expect(panel).to_be_hidden()
    assert shortcut.bounding_box()["x"] < icon.bounding_box()["x"]
    screenshot("shortcut")
    click(icon)
    expect(shortcut).to_be_hidden()
    expect(panel.locator("#fileCompareTray")).to_be_visible()
    panel.locator("#utilityPosition").select_option(label="左下角")
    expect(shortcut).to_be_in_viewport(ratio=.98)
    assert shortcut.bounding_box()["x"] > icon.bounding_box()["x"]
    click(shortcut)
    comparison = page.locator("#fileCompareDialog")
    expect(comparison.locator(".file-compare-pane")).to_have_count(2)
    expect(shortcut).to_be_hidden()
    expect(comparison.locator("#utilityButton")).to_be_visible()
    expect(panel).to_be_hidden()
    click(icon)
    expect(comparison.locator("#utilityPanel")).to_be_visible()
    expect(panel.locator("#fileCompareTray")).to_be_hidden()
    screenshot("comparison")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(comparison).to_be_visible()
    click(comparison.locator("#fileCompareClearAll"))
    confirmation = page.locator("#fileCompareClearDialog")
    expect(confirmation).to_be_visible()
    expect(icon).to_be_hidden()
    click(confirmation.get_by_role("button", name="取消", exact=True))
    expect(comparison.locator("#utilityButton")).to_be_visible()
    click(comparison.get_by_role("button", name="關閉檢查檔案比較"))
    expect(dialog.locator("#utilityButton")).to_be_visible()
    expect(shortcut).to_be_focused()
    icon.press("Home")
    expect(shortcut).to_be_in_viewport(ratio=.98)
    expect(check).to_be_checked()

    # Ordinary controls still work with one click, unlike the modal backdrop.
    click(icon)
    click(dialog.locator("#dataDialogBack"))
    expect(panel).to_be_hidden()
    expect(title).to_have_text("歷年醫囑清單")
    click(inspect)
    expect(pdf).to_be_visible()
    click(icon)
    expect(panel).to_be_visible()
    click_backdrop(page, dialog, touch=touch)
    expect(panel).to_be_hidden()
    expect(pdf).to_be_visible()
    click_backdrop(page, dialog, touch=touch)
    expect(dialog).to_be_hidden()
    expect(page.locator("body > #utilityDock #utilityButton")).to_be_visible()


def browser_test(preview):
    from playwright.sync_api import sync_playwright

    url = sys.stdin.read().strip()
    assert urlsplit(url).hostname == "127.0.0.1"
    if preview:
        preview.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            for width, height, touch in ((1440, 900, False), (390, 844, True)):
                page = browser.new_page(service_workers="block", has_touch=touch,
                                        viewport={"width": width, "height": height})
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(
                    url.split("#")[0]) else route.abort())
                errors = []
                page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                page.set_default_timeout(6000)

                def screenshot(name, page=page, width=width):
                    if preview:
                        page.screenshot(path=preview / f"dialog-{width}-{name}.png")

                try:
                    page.goto(url)
                    check_dialogs(page, touch, screenshot)
                    assert not errors, errors
                    print("PASS", width, "touch" if touch else "mouse", "report, PDF, image, comparison and backdrop")
                except Exception:
                    screenshot("failure")
                    raise
                finally:
                    page.close()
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
    from PIL import Image
    from test_review_history import MRN, HistorySDK
    from vghks_sdk.models import BinaryAsset

    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.selftest_biometry import synthetic_biometry_pdf
    from vghks_bot.settings import Settings

    class DialogSDK(HistorySDK):
        cataract_order_name = "Microsonography"

        def download_image(self, reference):
            output = io.BytesIO()
            Image.new("RGB", (640, 520), "#658a9c").save(output, format="PNG")
            return BinaryAsset(output.getvalue(), "image/png")

        def download_pdf(self, reference):
            return BinaryAsset(synthetic_biometry_pdf("24.08"), "application/pdf")

    with tempfile.TemporaryDirectory() as tmp:
        app = BotApplication(Settings(), Path(tmp), DialogSDK)
        try:
            key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
            work = app.workspace(key)
            member = {"mrn": MRN, "name": "合成病人一"}
            work.review.db.save("profile", {**member, "id": MRN, "status": "resolved"})
            work.review.db.save("draft", {"id": "current", "manual": [member]})
            with BotServer(0, app) as server:
                worker = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                worker.start()
                try:
                    command = [args.browser_python, "-B", __file__, "--browser"]
                    if args.preview_dir:
                        command.extend(["--preview-dir", str(args.preview_dir)])
                    subprocess.run(command, check=True, input=server.origin + "/#" + app.launch_token,
                                   text=True, timeout=105)
                finally:
                    server.shutdown()
                    worker.join(5)
        finally:
            app.close()


if __name__ == "__main__":
    main()
