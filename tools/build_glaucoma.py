"""Build and test the two private Windows research tools without a bundled roster."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.build_exe import notices, pdf_flags, write_windows_version  # noqa: E402
from tools.exe_profiles import EXCLUDED_MODULES  # noqa: E402
from tools.retina_downloader import sample  # noqa: E402
from tools.versioning import build_version  # noqa: E402
from vghks_bot.biometry import BIOMETRY_VARIANT_FILE  # noqa: E402
from vghks_bot.glaucoma_offline import ASSETS  # noqa: E402
from vghks_bot.retina_download import demo  # noqa: E402
from vghks_bot.server import STATIC  # noqa: E402

BUILD = ROOT / ".build" / "glaucoma"
DIST = ROOT / "dist"


def build(which, release, directory):
    name = "VGHKS-Glaucoma-" + which.capitalize()
    filename = name + ".exe"
    version = directory / "windows-version.txt"
    write_windows_version(version, "full" if which == "viewer" else "lite", filename, release)
    license_file = notices(directory / "notices") / "THIRD_PARTY_NOTICES.txt"
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--noupx", "--onefile", "--console",
        "--log-level", "WARN", "--name", name, "--version-file", version, "--paths", ROOT,
        "--workpath", directory, "--specpath", directory, "--distpath", directory / "out",
        "--additional-hooks-dir", ROOT / "tools" / "pyinstaller_hooks",
        "--copy-metadata", "vghks-sdk", "--exclude-module", "tkinter", "--exclude-module", "pytest",
        "--add-data", f"{license_file};vghks_bot/licenses",
    ]
    if which == "downloader":
        panel = ROOT / "vghks_bot" / "retina_download" / "panel.html"
        command.extend(["--hidden-import", "truststore", "--add-data", f"{panel};vghks_bot/retina_download",
                        "--add-data", f"{STATIC / 'palette.css'};vghks_bot/static"])
        for module in EXCLUDED_MODULES["basic"]:
            command.extend(["--exclude-module", module])
    else:
        from tools.glaucoma_demo import demo_image

        # Build only from a fresh synthetic SDK run, never from existing exports.
        with patch.object(demo, "_image", demo_image):
            archive = sample(directory / "synthetic", glaucoma=True)
        data = directory / "Glaucoma-DEMO.zip"
        archive.replace(data)
        retina = directory / "Retina-DEMO.zip"
        sample(directory / "synthetic-retina").replace(retina)
        marker = directory / BIOMETRY_VARIANT_FILE
        marker.write_bytes(b"full\n")
        command.extend([*pdf_flags("full"), "--add-data", f"{data};.", "--add-data", f"{retina};.",
                        "--add-data", f"{marker};vghks_bot", "--collect-data", "vghks_sheet_core"])
        for item in sorted({*ASSETS, "/glaucoma.html", "/glaucoma-workspace.html", "/retina.html"}):
            command.extend(["--add-data", f"{STATIC / item[1:]};vghks_bot/static"])
    print(f"Building {filename}", flush=True)
    env = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(BUILD / "cache")}
    subprocess.run([*command, ROOT / "tools" / f"glaucoma_{which}.py"], cwd=ROOT, env=env, check=True)
    output = directory / "out" / filename
    result = subprocess.run([output, "--self-test"], capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"離線合成測試失敗 {filename}\n{result.stderr.decode(errors='replace')[-2000:]}")
    report = json.loads(result.stdout)
    if report.get("ok") is not True or report["version"] != release:
        raise RuntimeError("離線自測或版本核對失敗。")
    DIST.mkdir(exist_ok=True)
    path = output.replace(DIST / filename)
    with path.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    print(f"{filename} ({path.stat().st_size / 1024**2:.1f} MiB) | self-test OK | SHA256 {sha}", flush=True)


def main():
    if sys.platform != "win32":
        raise SystemExit("請使用 Windows 建置。")
    parser = argparse.ArgumentParser(description="建置青光眼研究下載器與單機檢閱器")
    parser.add_argument("--only", choices=["downloader", "viewer"])
    args = parser.parse_args()
    release = build_version()
    BUILD.mkdir(parents=True, exist_ok=True)
    for which in ([args.only] if args.only else ["downloader", "viewer"]):
        with TemporaryDirectory(dir=BUILD) as temp:
            build(which, release, Path(temp))


if __name__ == "__main__":
    main()
