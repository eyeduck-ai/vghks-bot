"""Headless Edge smoke test for the two standalone glaucoma executables (Python 3.10+)."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import threading
from contextlib import contextmanager, suppress
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import ZipFile

from playwright.sync_api import Error, expect, sync_playwright

DEMO = ["DEMO1", "DEMO2"]
ROSTER = ["000000000001", "000000000002"]
EXAMS = {"Microsonography", "Visual field octopus (Hunphrey)", "Fundus Color Photo Picture, eac", "Pachometry"}


def startup_url(process):
    """Wait for the private loopback URL without logging the session fragment."""
    result = Queue()

    def read():
        for line in process.stdout:
            if re.fullmatch(rb"http://127\.0\.0\.1:\d+/\S+", line.strip()):
                result.put(line.strip().decode("ascii"))
                return
        result.put(None)

    threading.Thread(target=read, daemon=True).start()
    try:
        url = result.get(timeout=60)
    except Empty as exc:
        raise RuntimeError("等待本機網址逾時。") from exc
    if not url:
        raise RuntimeError("程式已結束，未取得本機網址。")
    return url


@contextmanager
def app_page(browser, folder, *command, roster_only=False):
    """Run a temporary copy. Only the demo downloader may start a scan."""
    with subprocess.Popen([*command, "--no-browser"], cwd=folder, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        page = browser.new_page(viewport={"width": 1480, "height": 940}, service_workers="block")
        errors = []
        try:
            url = startup_url(process)
            host = urlsplit(url).netloc

            def guard(route):
                request = route.request
                target = urlsplit(request.url)
                allowed = target.scheme == "http" and target.netloc == host
                if target.path == "/api/start":
                    allowed &= "--demo" in command
                if roster_only:
                    allowed &= (request.method, target.path) in {
                        ("GET", "/"), ("GET", "/favicon.ico"), ("POST", "/api/state"),
                        ("POST", "/api/roster"), ("POST", "/api/exit"),
                    }
                if not allowed or target.path.endswith("/glaucoma/queue"):
                    errors.append("攔截非預期的請求")
                    return route.abort()
                route.continue_()

            page.route("**/*", guard)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("response", lambda res: errors.append(res.status) if res.status >= 400 else None)
            page.set_default_timeout(15000)
            page.goto(url)
            yield page
            page.locator("#exit").click()
            status = process.wait(timeout=20)
            assert status == 0, status
            assert not errors, errors
        finally:
            if process.poll() is None:
                with suppress(Error, subprocess.TimeoutExpired):
                    page.once("dialog", lambda dialog: dialog.accept())
                    page.locator("#exit").click(timeout=2000)
                    process.wait(timeout=10)
                if process.poll() is None:
                    process.kill()
            page.close()


def capture(page, folder, name):
    if folder:
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=folder / (name + ".png"), full_page=True)


def manual_roster(page, preview):
    """Confirm synthetic identifiers locally. Never fill or submit the login form."""
    find = page.locator
    expect(find("#mrns")).to_be_visible()
    expect(find("#demo")).to_be_hidden()
    expect(find("#login")).to_be_hidden()
    find("#mrns").fill("\n".join(ROSTER))
    find("#confirmRoster").click()
    expect(find("#patients th")).to_have_text(ROSTER)
    for field in ("#username", "#password"):
        expect(find(field)).to_be_visible()
        expect(find(field)).to_have_value("")
    expect(find("#requests")).to_have_text("0")
    check_download_columns(page)
    capture(page, preview, "manual-roster")


def check_download_columns(page):
    headings = ["病歷號", "就診", "SOAP", "數值", "醫囑", "影像", "PDF", "手術", "缺漏", "進度"]
    expect(page.locator("#cohort thead th")).to_have_text(headings)
    expect(page.locator("body")).not_to_contain_text(re.compile("事審|審查"), use_inner_text=True)
    for row in page.locator("#patients tr").all():
        expect(row.locator("td")).to_have_count(len(headings) - 1)
        assert row.locator("td[data-title]").evaluate_all("cells => cells.map(td => td.dataset.title)") == headings[1:-1]


def download(page, folder, preview):
    find = page.locator
    expect(find("#toolName")).to_have_text("青光眼資料下載")
    expect(find("#demo")).to_be_visible()
    expect(find("#patients th")).to_have_text(DEMO)
    expect(find("#mrns")).to_be_hidden()
    find("#start").click()
    expect(find("#choose")).to_be_visible(timeout=60000)
    check_download_columns(page)
    choices = find("#options input")
    selected = find("#options input:checked")
    assert choices.count() > len(EXAMS)
    expect(selected).to_have_count(choices.count())
    find("#clear").click()
    expect(selected).to_have_count(0)
    find("#selectAll").click()
    expect(selected).to_have_count(choices.count())
    find("#defaults").click()
    assert set(selected.evaluate_all("nodes => nodes.map(node => node.value)")) == EXAMS
    capture(page, preview, "download-options")
    find("#download").click()
    expect(find("#export")).to_be_visible(timeout=90000)
    expect(find("#issues")).to_have_text("0")
    check_download_columns(page)
    find("#export").click()
    expect(find("#output")).to_be_visible(timeout=30000)
    archive = Path(find("#output").inner_text()).resolve(strict=True)
    assert archive.is_relative_to(folder) and archive.suffix == ".zip"
    with ZipFile(archive) as package:
        manifest = json.loads(package.read("manifest.json"))
        assert manifest["format"] == "glaucoma-offline-v1" and manifest["demo"] is True
        assert set(manifest["selected"]) == EXAMS
        assert [row["mrn"] for row in manifest["patients"]] == DEMO
        for row in manifest["patients"]:
            assert "reviews" not in row["counts"]
            assert "reviews" not in json.loads(package.read(row["path"]))
    return archive


def viewer(page, preview):
    summary = page.locator("#toolRunSummary")
    expect(summary).to_be_visible()
    expect(summary).to_have_text("合成示範 · 唯讀")
    find = page.frame_locator("#moduleFrame").locator
    expect(find("#g-add")).to_be_hidden()
    expect(find("#r-patient")).to_contain_text(DEMO[0])
    for selector in ("#r-handoff", "#r-refresh", "#r-queue"):
        expect(find(selector)).to_be_hidden()
    expect(find(".rt-column-head .rt-caption")).to_have_text(["OCT", "VF", "Color"])
    expect(find(".g-day")).to_have_count(2)
    # Only the issuing encounter carries the card, even when coverage extends to follow-up.
    expect(find(".g-day").first.locator(".g-rx").filter(has_text="Alphagan P")).to_have_count(0)
    expect(find(".g-day").last.locator(".g-rx").filter(has_text="Alphagan P")).to_contain_text("2M")
    expect(find(".g-day").first.locator(".g-rx").filter(has_text="Cosopt")).to_contain_text("3M")
    expect(find(".g-meds").filter(has_text="處方期間")).to_have_count(0)
    vf = find(".g-cell[data-column=vf]")
    expect(vf).to_have_count(2)
    # Each date has two separate VF reports, both with two images.
    expect(vf.locator(".g-photo")).to_have_count(4)
    tile = vf.first.locator(".g-tile").first
    tile.get_by_label("下一張").click()
    expect(tile.locator(".g-pager")).to_contain_text("2 / 2")
    tile.locator(".g-expand-report").click()
    expect(tile.locator(".g-sheets .g-photo")).to_have_count(2)
    expect(vf.first.locator(".g-tile").last.locator(".rt-num")).to_have_text("1 / 2")
    tile.locator(".g-expand-report").click()
    expect(tile.locator(".rt-num")).to_have_text("2 / 2")
    tile.locator("img").evaluate("img => img.decode()")
    capture(page, preview, "viewer-timeline")
    tile.locator(".g-photo").click()
    images = find("#g-source .rt-dot")
    expect(images).to_have_count(2)
    expect(images.last).to_have_attribute("aria-current", "true")
    page.keyboard.press("ArrowLeft")
    expect(images.first).to_have_attribute("aria-current", "true")
    page.keyboard.press("ArrowRight")
    expect(images.last).to_have_attribute("aria-current", "true")
    find("#g-source details summary").click()
    expect(find("#g-source pre")).to_contain_text("合成示範報告")
    for item in (images.last, images.first):
        item.click()
        find("#g-source .rt-original img").evaluate("img => img.decode()")
        # The surrounding workspace confirms comparison membership asynchronously.
        find(".attachment-compare input").click()
        expect(find(".attachment-compare input")).to_be_checked()
    find("#g-close").click()
    expect(tile.locator(".g-photo")).to_be_focused()
    expect(tile.locator(".rt-num")).to_have_text("2 / 2")
    page.locator("#fileCompareTray").click()
    panes = page.locator(".file-compare-pane img")
    expect(panes).to_have_count(2)
    for image in panes.all():
        image.evaluate("img => img.decode()")
    assert len(set(panes.evaluate_all("nodes => nodes.map(img => img.src)"))) == 2
    capture(page, preview, "viewer-compare")
    page.keyboard.press("Escape")
    page.locator("#fileCompareClear").click()
    page.locator(".compare-clear-dialog button[value=clear]").click()
    expect(page.locator("#fileCompareTray")).to_be_hidden()
    find(".rt-soap").first.click()
    expect(find("#g-body .soap-view")).to_contain_text("Cosopt")
    expect(find("#g-body .soap-view")).to_contain_text("慢性處方箋")
    find("#g-close").click()
    find('[data-view="trend"]').click()
    for exam in ("IOP", "Va"):
        expect(find(f'.gt-point[data-exam="{exam}"]')).to_have_count(4)
    for mechanism in ("prostaglandin", "beta", "alpha", "cai", "other"):
        expect(find(f'.gt-class-filter[data-mechanism="{mechanism}"]')).to_be_enabled()
    bars = find(".gt-rx[data-drug]")
    expect(bars).to_have_count(5)
    expect(find(".gt-prescription")).to_have_count(3)
    assert find(".gt-prescription").evaluate_all(
        "items => items.every(item => item.scrollHeight <= item.clientHeight + 1)")
    expect(find('.gt-rx[data-drug="Cosopt"][data-end="2025-05-19"]')).to_have_count(1)
    page.set_viewport_size({"width": 1480, "height": 1080})
    page.mouse.move(0, 0)
    if preview:
        expect(page.locator(".compare-feedback")).to_be_hidden(timeout=8000)
    capture(page, preview, "viewer-trend")
    cai = find('.gt-class-filter[data-mechanism="cai"]')
    cai.click()
    expect(bars).to_have_count(2)
    assert set(bars.evaluate_all("nodes => nodes.map(n => n.dataset.drug)")) == {"Cosopt", "Acetazolamide"}
    expect(find('.gt-point[data-exam="IOP"]')).to_have_count(4)
    capture(page, preview, "viewer-cai")
    for drug in ("Acetazolamide", "Cosopt"):
        find(f'.gt-rx[data-drug="{drug}"]').click()
        expect(find("#g-body .soap-view")).to_contain_text(drug)
        find("#g-close").click()
    cai.click()
    expect(bars).to_have_count(5)
    find('#g-toolbar [data-eye="OD"]').click()
    expect(find('.gt-point[data-eye="OS"]')).to_have_count(0)
    expect(find('.gt-rx[data-drug="Acetazolamide"]')).to_have_count(1)
    expect(find('.gt-rx[data-drug="Eybelis"]')).to_have_count(0)
    reports = find('.gt-report[data-kind="vf"]')
    expect(reports).to_have_count(4)
    reports.first.click()
    expect(images).to_have_count(2)
    find("#g-close").click()
    find('.gt-rx[data-drug="Xalatan"]').click()
    expect(find("#g-body .soap-view")).to_contain_text("Xalatan")
    find("#g-close").click()
    find("#r-rows button").last.click()
    expect(find("#r-patient")).to_contain_text(DEMO[1])
    expect(vf).to_have_count(2)
    expect(find(".rt-column-head .rt-caption")).to_have_text(["OCT", "VF", "Color", "Pachometry"])
    expect(find(".g-cell[data-column=pachometry] .g-photo")).to_have_count(1)
    systemic = find(".g-rx").filter(has_text="高滲透壓藥物")
    expect(systemic).to_have_count(2)
    assert all(not any(side in text for side in ("OD", "OS", "OU", "眼別未明"))
               for text in systemic.all_text_contents())
    entries = find(".g-procedure")
    expect(entries).to_have_count(2)
    for label, source in [("Iridotomy", "醫囑"), ("Trabeculectomy", "手術紀錄")]:
        item = entries.filter(has_text=label)
        expect(item).to_contain_text(source)
        item.click()
        expect(find("#g-body")).to_contain_text(label)
        expect(find("#g-body .g-editor")).to_have_count(0)
        find("#g-close").click()
    capture(page, preview, "special-events")
    find("#g-trend-tab").click()
    find('.gt-class-filter[data-mechanism="hyperosmotic"]').click()
    for eye in ("OS", "OD", "OU"):
        find(f'#g-toolbar [data-eye="{eye}"]').click()
        expect(find(".gt-rx")).to_have_count(2)
    capture(page, preview, "hyperosmotic")
    for drug, name in [("Isobide", "Isosorbide Solution 70% 1ml"), ("Mannitol", "Anol Inj 20% 100ml(Mannitol)")]:
        find(f'.gt-rx[data-drug="{drug}"]').click()
        expect(find("#g-body .soap-view")).to_contain_text(name)
        find("#g-close").click()
    find('.gt-report[data-kind="pachometry"]').click()
    expect(images).to_have_count(2)
    find("#g-close").click()


def joint_navigation(page, preview):
    """Keep separate patient state, even for two synthetic lists sharing identifiers."""
    gl = page.frame_locator("#moduleFrame")
    rt = page.frame_locator("#retinaFrame")
    g = gl.locator
    r = rt.locator
    def shared_timeline(find):
        expect(find(".rt-switches .rt-tabs [role=tab]")).to_have_text(["影像時間軸", "趨勢圖"])
        expect(find(".rt-switches .rt-eyes button")).to_have_text(["OD", "OS", "OU"])
        expect(find(".rt-commands .rt-settings-toggle")).to_be_visible()
        expect(find(".rt-filter .rt-expand-all")).to_have_text("展開所有報告")
        expect(find(".rt-fold-report, .g-fold-report")).to_have_count(0)
        expect(find(".rt-head-viewport .rt-column-head").first).to_be_visible()

    shared_timeline(g)
    g("#g-add").click()
    expect(g(".g-event-hint")).to_contain_text("單機補登")
    g(".g-editor [value=surgery]").check()
    g(".g-editor [name=kind]").select_option("trabeculectomy")
    g(".g-editor [name=eye]").select_option("OS")
    g(".g-editor [name=date]").fill(g(".g-day").first.get_attribute("data-date"))
    capture(page, preview, "manual-procedure")
    g(".g-editor [type=submit]").click()
    expect(g("#g-saved")).to_contain_text("僅限本次檢閱")
    expect(g(".g-procedure")).to_contain_text("Trabeculectomy · OS")
    g("#g-manual").click()
    g(".g-record").click()
    g("[data-delete]").click()
    g("[data-confirm]").click()
    expect(g(".g-procedure")).to_have_count(0)
    g("#g-history").click()
    expect(g("#g-body .rt-visit")).to_have_count(2)
    expect(g("#g-body .soap-view")).to_have_count(0)
    g("#g-body .rt-visit summary").first.click()
    expect(g("#g-body .soap-view")).to_have_count(1)
    page.keyboard.press("Escape")
    g("#g-timeline-tab").press("ArrowRight")
    expect(g("#g-trend-tab")).to_have_attribute("aria-selected", "true")
    expect(g(".gt-view")).to_be_visible()
    expect(g(".ctw-toolbar .ctw-units")).to_be_visible()
    g(".ctw-jump").click()
    expect(g(".rt-fold-date:focus")).to_have_count(1)
    g("#g-trend-tab").click()
    page.locator('[data-tool="retina"]').click()
    expect(page.locator("#toolSelectedCount")).to_have_text("4 位病人")
    expect(page.locator("#moduleFrame")).to_be_hidden()
    expect(r("#r-rows .patient-rail-item")).to_have_count(4)
    expect(r("#r-import")).to_be_hidden()
    expect(r("#r-refresh")).to_be_hidden()
    expect(r("#r-close")).to_be_hidden()
    # The bundled visits have fixed dates. Each patient opens with a rolling
    # 18-month display window, which can exclude the entire synthetic course.
    rt.get_by_role("button", name="清除日期篩選").click()
    expect(r(".rt-day").first).to_be_visible()
    r("#r-rows .patient-rail-item").last.click()
    expect(r("#r-patient")).to_contain_text("DEMO4")
    rt.get_by_role("button", name="清除日期篩選").click()
    expect(r(".rt-day").first).to_be_visible()
    shared_timeline(r)
    capture(page, preview, "combined-ivi-timeline")
    rt.get_by_role("tab", name="趨勢圖").click()
    expect(r(".tr-toolbar")).to_be_visible()
    expect(r(".ctw-toolbar .ctw-units")).to_be_visible()
    page.locator("#switchAnalysis").click()
    expect(page.locator("#toolSelectedCount")).to_have_text("2 位病人")
    expect(g("#r-patient")).to_contain_text(DEMO[0])
    expect(g("#g-trend")).to_be_visible()
    page.locator("#switchAnalysis").click()
    expect(r("#r-patient")).to_contain_text("DEMO4")
    expect(r(".tr-toolbar")).to_be_visible()
    page.locator("#switchAnalysis").click()
    g("#g-trend-tab").press("Home")
    expect(g("#g-timeline-tab")).to_have_attribute("aria-selected", "true")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloader", type=Path, default=Path("dist/VGHKS-Glaucoma-Downloader.exe"))
    parser.add_argument("--viewer", type=Path, default=Path("dist/VGHKS-Glaucoma-Viewer.exe"))
    parser.add_argument("--preview-dir", type=Path)
    parser.add_argument("--manual-roster", action="store_true",
                        help="另啟非示範下載器，只在本機核對合成名單與空白登入欄位，不登入。")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp, sync_playwright() as client:
        folder = Path(tmp).resolve()
        downloader = shutil.copy2(args.downloader, folder / args.downloader.name)
        reader = shutil.copy2(args.viewer, folder / args.viewer.name)
        browser = client.chromium.launch(channel="msedge", headless=True)
        try:
            if args.manual_roster:
                with app_page(browser, folder, downloader, roster_only=True) as page:
                    manual_roster(page, args.preview_dir)
                print("PASS: local synthetic roster only, no login")
            with app_page(browser, folder, downloader, "--demo") as page:
                archive = download(page, folder, args.preview_dir)
            before = hashlib.sha256(archive.read_bytes()).digest()
            setting = folder / "Glaucoma-Viewer.local.json"
            setting.write_text(json.dumps({"archive": str(archive.relative_to(folder))}), encoding="utf-8")
            with app_page(browser, folder, reader) as page:
                viewer(page, args.preview_dir)
                find = page.frame_locator("#moduleFrame").locator
                find("[data-view=timeline]").click()
                find("#g-clear").click()
                find(".g-report-pick input").first.check()
                find("#g-export").click()
                proof = find(".r-proof")
                proof.locator("input[type=checkbox]").check()
                with page.expect_download() as event:
                    proof.get_by_text("下載單檔網頁").click()
                content = event.value.path().read_text(encoding="utf-8")
                assert "data:image/jpeg;base64," in content and "/analysis/asset" not in content
            setting.unlink()
            assert hashlib.sha256(archive.read_bytes()).digest() == before
            with app_page(browser, folder, reader) as page:
                expect(page.locator("#toolRunSummary")).to_have_text("合成示範 · 原檔唯讀，補登僅保留至結束程式")
                find = page.frame_locator("#moduleFrame").locator
                expect(find(".g-day")).to_have_count(2)
                cards = find(".g-photo img")
                expect(cards).to_have_count(8)
                for card in cards.all():
                    assert card.evaluate("async img => {await img.decode(); return img.naturalWidth}") == 960
                capture(page, args.preview_dir, "built-in-timeline")
                joint_navigation(page, args.preview_dir)
                page.set_viewport_size({"width": 460, "height": 800})
                expect(find("#r-patient")).to_contain_text(DEMO[0])
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert find("body").evaluate("node => node.scrollWidth <= window.innerWidth")
                capture(page, args.preview_dir, "built-in-narrow")
                page.locator("#switchAnalysis").click()
                expect(page.locator("#retinaFrame")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.frame_locator("#retinaFrame").locator("body").evaluate("node=>node.scrollWidth<=innerWidth")
                page.locator("#switchAnalysis").click()
        finally:
            browser.close()
    print("PASS: demo download, ZIP, IVI/glaucoma switch, VF, comparison, SOAP and trends")


if __name__ == "__main__":
    main()
