"""Local ophthalmology preview using only explicitly configured archives or synthetic data."""
from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vghks_bot import __version__  # noqa: E402
from vghks_bot.glaucoma_offline import ASSETS, Offline, ViewerServer  # noqa: E402
from vghks_bot.server import STATIC  # noqa: E402


def demo_path(temp, *, glaucoma=True):
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / ("Glaucoma-DEMO.zip" if glaucoma else "Retina-DEMO.zip")
    from tools.retina_downloader import sample

    return sample(Path(temp) / ("glaucoma" if glaucoma else "retina"), glaucoma=glaucoma)


def default_archives(folder):
    """Read only the explicit workstation setting, never scan for patient data."""
    config = folder / "Glaucoma-Viewer.local.json"
    try:
        settings = json.loads(config.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None, None
    if not isinstance(settings, dict):
        raise ValueError("無效的本機檢閱設定。")
    return (_zip_path(folder, settings.get("archive")),
            _zip_path(folder, settings["retina_archive"]) if "retina_archive" in settings else None)


def _zip_path(folder, value):
    if not isinstance(value, str):
        raise ValueError("無效的本機檢閱設定。")
    path = Path(value)
    if (path.suffix.lower() != ".zip" or path.drive.startswith("\\\\")
            or (path.anchor and not path.is_absolute()) or ":" in str(path)[len(path.drive):]):
        raise ValueError("請指定本機 ZIP。")
    return folder / path


def self_test(app):
    from pypdfium2 import PdfDocument

    from vghks_bot.glaucoma import preview_pdf

    # Exercise the bundled native PDF renderer and the in-memory ZIP preview path.
    stream = BytesIO()
    document = PdfDocument.new()
    try:
        document.new_page(120, 160).close()
        document.save(stream)
    finally:
        document.close()
    members = app.archive.members
    ok = app.archive.demo and len(members) == 2 and all(
        (STATIC / name).is_file() for name in ["glaucoma-workspace.html", "glaucoma.html", "retina.html", *(s[1:] for s in ASSETS)])
    ok &= app.retina_count == 4 and app.retina.library.path is None
    for mrn in app.retina.library.members():
        ok &= bool(app.retina.handle("read", {"mrn": mrn, "lazy_records": True})["dates"])
    ok &= preview_pdf(stream.getvalue()).startswith(b"\x89PNG\r\n\x1a\n")
    for member in members:
        mrn = member["mrn"]
        data = app.archive.read(mrn)
        reports = [r for day in data["dates"] for r in day["reports"]]
        expected = {"oct", "vf", "color"}
        if mrn == "DEMO2":
            expected.add("pachometry")
            ok &= {m["drug"] for m in data["medications"] if m["mechanisms"] == ["hyperosmotic"]
                   and not m["eye"]} == {"Isobide", "Mannitol"}
            ok &= {e["kind"] for d in data["dates"] for e in d["events"]} == {"iridotomy", "trabeculectomy"}
        ok &= {r["kind"] for r in reports} == expected
        ok &= any(m["chronic"] and m["end"] for m in data["medications"])
        ok &= any(m["exam"].startswith("IOP") for d in data["dates"] for m in d["measurements"])
        for report in reports:
            for image in report["images"]:
                content, mime = app.archive.asset(mrn, report["id"], image["digest"])
                ok &= bool(content) and mime == image["mime"]
        for day in data["dates"]:
            for visit in day["visits"]:
                ok &= bool(app.archive.soap(mrn, visit["id"], visit["updated_at"])["soap"])
    print(json.dumps({"ok": ok, "version": __version__}))
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description="青光眼與 IVI 分析單機檢閱器")
    parser.add_argument("archive", nargs="?", type=Path, help="下載器匯出的 ZIP，省略時依本機設定或開啟合成示範")
    parser.add_argument("--demo", action="store_true", help="略過本機設定，開啟合成示範")
    parser.add_argument("--self-test", action="store_true", help="執行合成資料自測")
    parser.add_argument("--no-browser", action="store_true", help="僅顯示本機網址")
    args = parser.parse_args()
    try:
        with TemporaryDirectory() as temp:
            folder = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
            path, retina_path = args.archive, None
            if not (args.self_test or args.demo or path):
                path, retina_path = default_archives(folder)
            if args.self_test or args.demo or path is None:
                path, retina_path = demo_path(temp), demo_path(temp, glaucoma=False)
            app = Offline(path, retina_path=retina_path)
            try:
                if args.self_test:
                    return self_test(app)
                with ViewerServer(app) as server:
                    url = server.origin + "/#" + app.launch_token
                    print(f"眼科分析單機檢閱器 {__version__}　僅供本機檢閱，請勿轉傳網址。")
                    print(url, flush=True)
                    if not args.no_browser:
                        webbrowser.open(url)
                    server.run()
            finally:
                app.close()
    except (OSError, ValueError):
        print("開啟失敗。請核對 Glaucoma-Viewer.local.json、ZIP 路徑、檔案完整性與讀取權限。")
        if not args.no_browser and not args.self_test and sys.stdin.isatty():
            input("按 Enter 結束。")
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
