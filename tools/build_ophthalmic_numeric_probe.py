"""Build and exercise the standalone ophthalmic numeric diagnostic on Windows."""

from __future__ import annotations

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
from tools.verify_repository import check_sdk_installation  # noqa: E402

EXE_NAME = "VGHKS-Ophthalmic-Numeric-Diagnostic"


def main():
    if sys.platform != "win32":
        raise SystemExit("請在 Windows 上建置診斷 EXE。")
    sdk_commit = check_sdk_installation()
    build = ROOT / ".build" / "ophthalmic-numeric-probe"
    build.mkdir(parents=True, exist_ok=True)
    environment = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(build / "cache")}
    exclusions = [flag for name in (*EXCLUDED_MODULES["basic"], "tkinter", "pytest")
                  for flag in ("--exclude-module", name)]
    license_path = notices(build / "licenses") / "THIRD_PARTY_NOTICES.txt"
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--noupx", "--onefile", "--console",
               "--log-level", "WARN", "--name", EXE_NAME, "--distpath", str(ROOT / "dist"),
               "--workpath", str(build), "--specpath", str(build), "--paths", str(ROOT),
               "--add-data", f"{license_path};vghks_bot/licenses", "--copy-metadata", "vghks-sdk",
               "--hidden-import", "truststore", *exclusions, str(ROOT / "tools" / "ophthalmic_numeric_probe.py")]
    subprocess.run(command, check=True, cwd=ROOT, env=environment)
    executable = ROOT / "dist" / f"{EXE_NAME}.exe"
    with TemporaryDirectory(dir=build) as directory:
        report = Path(directory) / "self-test.json"
        subprocess.run([str(executable), "--self-test", "--output", str(report)], check=True, timeout=90)
        result = json.loads(report.read_text(encoding="utf-8"))
        if result.get("ok") is not True or result.get("sdk_commit") != sdk_commit:
            raise RuntimeError("診斷 EXE 自測失敗或封裝的 SDK commit 不符。")
    print(f"{executable} ({executable.stat().st_size / (1024 * 1024):.1f} MiB)")


if __name__ == "__main__":
    main()
