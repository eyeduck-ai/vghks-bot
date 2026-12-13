"""Entry point for the standalone, fixed-cohort Windows downloader."""
from __future__ import annotations

import argparse
import json
import re
import sys
import webbrowser
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vghks_bot.retina_download import demo  # noqa: E402
from vghks_bot.retina_download.archive import verify_zip  # noqa: E402
from vghks_bot.retina_download.job import Job  # noqa: E402
from vghks_bot.retina_download.server import Server  # noqa: E402

DEMO_MRNS = tuple(f"DEMO{i}" for i in range(1, 5))


def patient_list(raw):
    mrns = tuple(raw.split())
    if len(set(mrns)) != 4 or len(mrns) != 4 or not all(re.fullmatch("[0-9]{1,12}", m) for m in mrns):
        raise ValueError("需指定四個不同的病歷號。")
    return mrns


def cohort():
    if getattr(sys, "frozen", False):
        path = Path(sys._MEIPASS) / "cohort.txt"
    else:
        path = Path(__file__).resolve().parents[1] / ".local" / "retina-patients.txt"
    return patient_list(path.read_text(encoding="utf-8-sig"))


@contextmanager
def single_instance(folder):
    import msvcrt

    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def self_test():
    if getattr(sys, "frozen", False):
        cohort()  # Validate the embedded configuration without printing or querying it.
    with TemporaryDirectory() as folder:
        job = Job(Path(folder), DEMO_MRNS, demo=True, connector=demo.connect)
        job.sleep = lambda _: None
        with Server(job) as server:
            if b"accessReason" not in server.panel:
                return 1
        job.action("start", {"username": "demo", "password": "demo"})
        with job.cv:
            job.cv.wait_for(lambda: job.state["phase"] != "scan", timeout=20)
            if job.state["phase"] != "choose":
                return 1
            selected = [o["name"] for o in job.state["options"] if o["selected"]]
        if len(selected) != 3:
            return 1
        job.action("download", {"selected": selected})
        job.thread.join(20)
        if job.state["phase"] != "ready" or job.state["issues"]:
            return 1
        job.action("export", {})
        job.thread.join(20)
        if job.state["phase"] != "done":
            return 1
        info = verify_zip(job.state["output"])
        ok = info["demo"] and len(info["patients"]) == 4 and all(
            p["counts"]["images"] == 12 and p["counts"]["visits"] == 2
            and p["counts"]["soap"] == p["counts"]["numeric"] == 2
            and p["counts"]["reviews"] == p["counts"]["surgeries"] == 1 for p in info["patients"])
        print(json.dumps({"ok": ok, "sdk": info["sdk"], "files": len(info["files"])}))
        return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description="視網膜病歷下載工具")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--self-test", action="store_true", help="離線合成資料自測")
    mode.add_argument("--verify", type=Path, metavar="ZIP", help="離線校驗 ZIP")
    mode.add_argument("--demo", action="store_true", help="使用合成資料試用，無須院內網路")
    parser.add_argument("--no-browser", action="store_true", help="只顯示本機網址")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.verify:
        try:
            result = verify_zip(args.verify)
            print(json.dumps({"ok": True, "files": len(result["files"]), "demo": result["demo"],
                              "issues": sum(len(p["issues"]) for p in result["patients"])}))
            return 0
        except (BadZipFile, KeyError, OSError, TypeError, ValueError):
            print("無法通過 ZIP 校驗。")
            return 1
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd() / ".local"
    folder = base / ("Retina-demo" if args.demo else "Retina-data")
    try:
        with single_instance(folder):
            job = (Job(folder, DEMO_MRNS, demo=True, connector=demo.connect)
                   if args.demo else Job(folder, cohort()))
            with Server(job) as server:
                print("視網膜病歷下載工具　請保留此視窗，結束時請按網頁的「結束程式」。")
                print("若瀏覽器未開啟，請在本機開啟下列專用網址，請勿轉傳。")
                print(server.url, flush=True)
                if not args.no_browser:
                    webbrowser.open(server.url)
                server.run()
    except (OSError, ValueError):
        print("啟動失敗。請確認未重複執行，並將 EXE 放在可寫入的本機資料夾。")
        if sys.stdin.isatty():
            input("按 Enter 結束。")
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
