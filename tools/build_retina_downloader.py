"""Private, single-file Windows build. Never publish a cohort-specific executable."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.build_exe import notices  # noqa: E402
from tools.exe_profiles import EXCLUDED_MODULES  # noqa: E402
from tools.retina_downloader import cohort, patient_list  # noqa: E402
from tools.verify_repository import check_sdk_installation  # noqa: E402

NAME = "VGHKS-Retina-Downloader"


def main():
    if sys.platform != "win32":
        raise SystemExit("請使用 Windows 建置。")
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdin", action="store_true", help="從標準輸入讀取四個病歷號")
    args = parser.parse_args()
    check_sdk_installation()
    mrns = patient_list(sys.stdin.read()) if args.stdin else cohort()
    build = ROOT / ".build" / "retina-downloader"
    build.mkdir(parents=True, exist_ok=True)
    panel = ROOT / "vghks_bot/retina_download/panel.html"
    license_path = notices(build / "licenses") / "THIRD_PARTY_NOTICES.txt"
    env = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(build / "cache")}
    with TemporaryDirectory(dir=build) as tmp:
        roster = Path(tmp) / "cohort.txt"
        roster.write_text("\n".join(mrns), encoding="ascii")
        command = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--noupx", "--onefile",
            "--console", "--name", NAME, "--paths", str(ROOT), "--workpath", tmp, "--specpath",
            tmp, "--distpath", str(ROOT / "dist"), "--log-level", "WARN", "--hidden-import",
            "truststore", "--copy-metadata", "vghks-sdk", "--add-data", f"{roster};.",
            "--add-data", f"{panel};vghks_bot/retina_download",
            "--add-data", f"{ROOT / 'vghks_bot/static/palette.css'};vghks_bot/static",
            "--add-data", f"{license_path};vghks_bot/licenses",
        ]
        for module in (*EXCLUDED_MODULES["basic"], "tkinter", "pytest"):
            command.extend(("--exclude-module", module))
        subprocess.run([*command, str(ROOT / "tools/retina_downloader.py")], cwd=ROOT,
                       env=env, check=True)
    exe = ROOT / "dist" / f"{NAME}.exe"
    result = subprocess.run([str(exe), "--self-test"], capture_output=True, timeout=120, check=True)
    if not json.loads(result.stdout)["ok"]:
        raise RuntimeError("打包離線自測失敗。")
    print(f"{exe} ({exe.stat().st_size / 1024**2:.1f} MiB) | self-test OK")


if __name__ == "__main__":
    main()
