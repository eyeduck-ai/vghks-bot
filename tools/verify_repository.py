"""Check the source-only publication boundary before building a public release."""
from __future__ import annotations

import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vghks_bot import __version__  # noqa: E402

UNSTAGED_PUBLIC_ASSETS = (
    "app-design.css", "palette.css",
    "cataract-biometry-exchange.js",
    "cataract-biometry-review.css", "cataract-biometry-review.js",
    "cataract-biometry.css", "cataract-biometry.js", "cataract-scans.css", "cataract-scans.js",
    "entry-layout.css",
    "review-archive.js",
    "retina.html", "retina.js", "retina.css", "retina-gallery.css", "retina-shell.js", "retina-shell.css",
    "clinical-image-viewer.js", "clinical-timeline.js", "glaucoma-events.js", "clinical-time-window.js", "clinical-time-window.css", "clinical-export.js", "clinical-paper.css", "glaucoma-export.js", "glaucoma-paper.css",
    "retina-export.js", "retina-paper.css", "retina-trend.js", "retina-trend.css",
    "retina-workspace.html", "retina-workspace.js",
    "workspace-content.css", "workspace-shell.css", "workspace-sidebar.js",
)


def check_metadata(root=ROOT, tag=""):
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if project["version"] != __version__:
        raise ValueError("pyproject.toml and vghks_bot.__version__ must match")
    if tag and tag != "v" + __version__:
        raise ValueError(f"Release tag must equal v{__version__}")
    readme = (root / "README.md").read_text(encoding="utf-8")
    if f"版本 **{__version__}**" not in readme:
        raise ValueError(f"README.md must show version {__version__}")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    if f"## {__version__}" not in changelog:
        raise ValueError(f"CHANGELOG.md must have a section for {__version__}")
    sdk = next(v for v in project["dependencies"] if v.startswith("vghks-sdk @ "))
    if not re.search(r"@[a-f0-9]{40}$", sdk):
        raise ValueError("Pin vghks-sdk to a full commit")
    locked_requirements = (root / "requirements-build.lock.txt").read_text(encoding="utf-8").splitlines()
    if sdk not in locked_requirements:
        raise ValueError("Build lock and project SDK commits differ")
    core, _, revision = core_requirement(root)
    if core not in locked_requirements:
        raise ValueError("Build lock and project sheet-core commits differ")
    biometry, _, _ = biometry_requirement(root)
    if biometry not in locked_requirements:
        raise ValueError("Build lock and project biometry-parser commits differ")
    if json.loads((root / "tests/fixtures/gas_contract.json").read_text(encoding="utf-8"))["revision"] != revision:
        raise ValueError("GAS contract and sheet-core commits differ")
    defaults = json.loads((root / "vghks_bot/defaults.json").read_text(encoding="utf-8"))
    if defaults.get("username") or defaults.get("password"):
        raise ValueError("Public builds must have blank login defaults")
    return project["version"]


def core_requirement(root=ROOT):
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirement = next(v for v in project["dependencies"] if v.startswith("vghks-sheet-core @ "))
    match = re.fullmatch(r"vghks-sheet-core @ git\+(https://github\.com/eyeduck-ai/op_spreadsheet\.git)@([a-f0-9]{40})#subdirectory=packages/python", requirement)
    if not match:
        raise ValueError("Pin vghks-sheet-core to a full canonical Git commit")
    return requirement, match[1], match[2]


def check_core_installation(root=ROOT):
    requirement, url, revision = core_requirement(root)
    try:
        provenance = json.loads(importlib.metadata.distribution("vghks-sheet-core").read_text("direct_url.json") or "{}")
    except (importlib.metadata.PackageNotFoundError, ValueError) as exc:
        raise ValueError("Cannot verify installed vghks-sheet-core; reinstall the pinned core") from exc
    vcs = provenance.get("vcs_info", {}) if isinstance(provenance, dict) else {}
    if (not isinstance(provenance, dict) or not isinstance(vcs, dict) or provenance.get("url") != url
            or vcs.get("vcs") != "git" or vcs.get("commit_id") != revision
            or provenance.get("subdirectory") != "packages/python"):
        raise ValueError("Installed vghks-sheet-core differs from the pinned commit; run "
                         f'python -m pip install --no-deps --force-reinstall "{requirement}"')
    return revision


def biometry_requirement(root=ROOT):
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirement = next(item for item in project["dependencies"] if item.startswith("biometry-parser[ocr] @ "))
    match = re.fullmatch(r"biometry-parser\[ocr\] @ git\+(https://github\.com/eyeduck-ai/biometry-parser\.git)@([a-f0-9]{40})", requirement)
    if not match:
        raise ValueError("Pin biometry-parser to a full canonical Git commit")
    return requirement, match[1], match[2]


def check_biometry_installation(root=ROOT):
    requirement, url, revision = biometry_requirement(root)
    try:
        provenance = json.loads(importlib.metadata.distribution("biometry-parser").read_text("direct_url.json") or "{}")
    except (importlib.metadata.PackageNotFoundError, ValueError) as exc:
        raise ValueError("Cannot verify installed biometry-parser; reinstall the pinned parser") from exc
    vcs = provenance.get("vcs_info", {}) if isinstance(provenance, dict) else {}
    if (not isinstance(provenance, dict) or not isinstance(vcs, dict) or provenance.get("url") != url
            or vcs.get("vcs") != "git" or vcs.get("commit_id") != revision):
        raise ValueError("Installed biometry-parser differs from the pinned commit; run "
                         f'python -m pip install --no-deps --force-reinstall "{requirement}"')
    return revision


def check_sdk_installation(root=ROOT):
    """A matching release version does not prove the pinned Git revision is installed."""
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirement = next(v for v in project["dependencies"] if v.startswith("vghks-sdk @ "))
    url, _, revision = requirement.removeprefix("vghks-sdk @ git+").rpartition("@")
    try:
        provenance = json.loads(importlib.metadata.distribution("vghks-sdk").read_text("direct_url.json") or "{}")
    except (importlib.metadata.PackageNotFoundError, ValueError) as exc:
        raise ValueError("Cannot verify installed vghks-sdk; reinstall the pinned SDK") from exc
    vcs = provenance.get("vcs_info", {}) if isinstance(provenance, dict) else {}
    if (not isinstance(provenance, dict) or not isinstance(vcs, dict) or provenance.get("url") != url
            or vcs.get("vcs") != "git" or vcs.get("commit_id") != revision):
        raise ValueError("Installed vghks-sdk differs from the pinned commit; run "
                         f'python -m pip install --no-deps --force-reinstall "{requirement}"')
    return revision


def check_paths(paths):
    forbidden = {".build", ".local", ".venv", ".playwright-cli", ".ruff_cache", "output",
                 "dist", "build", "private", "__pycache__", "glaucoma-data", "glaucoma-demo",
                 "vghks-bot-data", "vghks-opd-data", "vghks-calendar-data", "vghks-calendar-monitor-data"}
    for name in paths:
        path = PurePosixPath(name.lower())
        if (any(part in forbidden for part in path.parts) or path.suffix in
                {".sqlite", ".sqlite3", ".db", ".exe", ".pem", ".key", ".p12", ".pfx", ".log", ".har", ".jsonl", ".zip"}
                or re.search(r"\.(?:db|sqlite3?)-", path.name)
                or path.name in {".env", "defaults.private.json", ".instance.json", "glaucoma-patients.txt"}
                or path.name.startswith(".env.") and path.name != ".env.example"
                or re.match(r"(?:credentials|service[-_]account|client_secret).*\.json$", path.name)):
            raise ValueError("Local-only file is tracked: " + name)


def source_paths(root=ROOT):
    result = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                            cwd=root, check=True, capture_output=True)
    return sorted(set(p for p in result.stdout.decode("utf-8").split("\0") if p))


def tracked_directory(relative, *, root=ROOT, suffixes=None):
    """Public packaging may only include files from the repository index."""
    result = subprocess.run(["git", "ls-files", "-z", "--cached", "--", relative],
                            cwd=root, check=True, capture_output=True)
    paths = sorted({name for name in result.stdout.decode("utf-8").split("\0") if name})
    paths = [name for name in paths if suffixes is None or PurePosixPath(name).suffix in suffixes]
    check_contents(root, paths)
    return [root / name for name in paths]


def bundled_static_assets(root=ROOT):
    """Include the named public assets in local builds before staging."""
    directory = "vghks_bot/static"
    static = tracked_directory(directory, root=root)
    additional = [f"{directory}/{name}" for name in UNSTAGED_PUBLIC_ASSETS]
    check_contents(root, additional)
    return sorted(set(static).union(root / name for name in additional))


def check_contents(root, paths):
    if not paths:
        raise ValueError("No source files found in the repository")
    check_paths(paths)
    for name in paths:
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Linked source file cannot be published: " + name)
        content = path.read_bytes()
        if len(content) > 5 * 1024 * 1024:
            raise ValueError("Large artifact should not be committed: " + name)
        if re.search(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----\r?\n[A-Za-z0-9+/=]{20}", content):
            raise ValueError("Private key material found in: " + name)


def main():
    version = check_metadata(tag=os.environ.get("RELEASE_TAG", ""))
    sdk_commit = check_sdk_installation()
    core_commit = check_core_installation()
    biometry_commit = check_biometry_installation()
    paths = source_paths()
    check_contents(ROOT, paths)
    print(f"Source boundary OK: {len(paths)} files, version {version}, SDK {sdk_commit}, sheet core {core_commit}, biometry parser {biometry_commit}")


if __name__ == "__main__":
    main()
