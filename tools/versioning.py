"""Plan and apply one version per batch of product changes, without touching Git refs."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCT = ("vghks_bot", "run.py", "pyproject.toml", "requirements-build.lock.txt",
           "tools/build_exe.py", "tools/exe_profiles.py", "tools/pyinstaller_hooks")
LEVELS = ("auto", "patch", "minor", "major")
DEFAULT_SUMMARIES = ("調整不相容的介面或資料格式，升級前請備份資料。", "新增主程式功能。", "修正主程式問題。")
NUMBER = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
FIELDS = {
    "pyproject.toml": rf'(?m)^version\s*=\s*["\']({NUMBER})["\']',
    "vghks_bot/__init__.py": rf'(?m)^__version__\s*=\s*["\']({NUMBER})["\']',
    "README.md": rf"版本 \*\*({NUMBER})\*\*",
}


def git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if result.returncode:
        raise ValueError(f"無法讀取 Git 版本歷史（git {args[0]}），請確認使用完整的專案 checkout。")
    return result.stdout.decode("utf-8", errors="replace").rstrip("\n")


def parts(version):
    if not re.fullmatch(NUMBER, version):
        raise ValueError(f"版本格式應為 X.Y.Z，收到 {version!r}")
    return tuple(map(int, version.split(".")))


def project_version(text):
    return parts(tomllib.loads(text)["project"]["version"])


def impact(message):
    header = message.split("\n", 1)[0]
    if (re.match(r"^\w+(?:\([^)]*\))?!:", header)
            or re.search(r"(?m)^BREAKING[ -]CHANGE:", message)):
        return 3
    return 2 if re.match(r"^feat(?:\([^)]*\))?:", header, re.I) else 1


def required(root, base, end=None, minimum=0):
    """Use the net shipped changes. A revert or a release-only edit adds no bump."""
    version = project_version(git(root, "show", f"{base}:pyproject.toml"))
    revisions = [base, end] if end else [base]
    changed = git(root, "diff", "--numstat", "--no-ext-diff", "-I", "^(__version__|version) *=",
                  *revisions, "--", *PRODUCT)
    if not end and not changed:
        changed = git(root, "ls-files", "--others", "--exclude-standard", "--", *PRODUCT)
    level = minimum
    if changed:
        messages = git(root, "log", "--format=%B", "-z", f"{base}..{end or 'HEAD'}", "--", *PRODUCT)
        level = max(level, *(impact(message) for message in messages.split("\0")))
        # A new advanced-tool entry is visible even before the first feat commit.
        page = "vghks_bot/static/bot.html"
        if level == 1 and page in changed:
            patch = git(root, "diff", "--no-ext-diff", "-U0", *revisions, "--", page)
            added, removed = (set(re.findall(rf"(?m)^{sign}.*?data-tool=['\"]([^'\"]+)", patch))
                              for sign in (r"\+", "-"))
            if added - removed:
                level = 2
    if not level:
        return version
    index = 3 - level
    return version[:index] + (version[index] + 1,) + (0,) * (level - 1)


def next_version(root, current, bump):
    if git(root, "rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("版本判斷需要完整 Git 歷史，請先執行 git fetch --unshallow。")
    # Follow the release line across merges. An untagged internal build also
    # reserves its version once the version change is committed.
    anchors = git(root, "log", "--first-parent", "-2", "--format=%H", "-G", "^version *=",
                  "--", "pyproject.toml").splitlines()
    if not anchors:
        raise ValueError("找不到 pyproject.toml 的版本歷史。")
    head = project_version(git(root, "show", "HEAD:pyproject.toml"))
    if current < head:
        raise ValueError("工作區版號低於已提交版本。")
    target = required(root, anchors[0], minimum=LEVELS.index(bump))
    # A feature and its version edit can land in the same commit. Validate
    # that batch as well, so an undersized manual bump cannot bypass CI.
    if len(anchors) == 2:
        target = max(target, required(root, anchors[1], anchors[0]))
    # Also enforce the highest impact since the last official release, even
    # with multiple intermediate builds or a merge from another branch.
    tags = git(root, "tag", "--merged", "HEAD", "--list", "v*").splitlines()
    published = max((parts(t[1:]) for t in tags if re.fullmatch("v" + NUMBER, t)), default=None)
    if published:
        tag = "refs/tags/v" + ".".join(map(str, published))
        if project_version(git(root, "show", f"{tag}:pyproject.toml")) != published:
            raise ValueError(f"{tag} 與該次提交的專案版本不符。")
        target = max(target, required(root, tag))
    return head, max(current, target)


def release_notes(text, current, target, head):
    titles = list(re.finditer(rf"(?m)^## ({NUMBER})\r?$", text))
    versions = [m[1] for m in titles]
    if versions.count(current) != 1 or versions[0] not in (current, target):
        raise ValueError("CHANGELOG.md 的最新版本與專案不一致。")
    if versions[0] == target:
        if versions.count(target) != 1:
            raise ValueError(f"CHANGELOG.md 有重複的 {target} 章節。")
        return text
    if target in versions:
        raise ValueError(f"CHANGELOG.md 已使用過 {target}。")
    newline = "\r\n" if "\r\n" in text else "\n"
    new = parts(target)
    # Commit text can contain private context. Never copy it into release ZIPs.
    summary = DEFAULT_SUMMARIES[0 if new[0] != head[0] else 1 if new[1] != head[1] else 2]
    start = titles[0].start()
    if parts(current) > head:
        # Raising the impact of a pending batch should not invent an extra
        # release. Keep the user's draft, replacing only our own default text.
        end = titles[1].start() if len(titles) > 1 else len(text)
        if text[titles[0].end():end].strip() not in {"- " + line for line in DEFAULT_SUMMARIES}:
            return text[:titles[0].start(1)] + target + text[titles[0].end(1):]
        text = text[:start] + text[end:]
    return text[:start] + newline.join([f"## {target}", "", f"- {summary}", "", ""]) + text[start:]


def sync_version(root=ROOT, *, write=False, bump="auto"):
    for name in (*FIELDS, "CHANGELOG.md"):
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"拒絕更新連結檔案 {name}。")
    files = {name: (root / name).read_bytes().decode("utf-8") for name in (*FIELDS, "CHANGELOG.md")}
    current = project_version(files["pyproject.toml"])
    old = ".".join(map(str, current))
    edits = {}
    for name, pattern in FIELDS.items():
        matches = list(re.finditer(pattern, files[name]))
        if len(matches) != 1 or matches[0][1] != old:
            raise ValueError(f"{name} 必須有唯一且與 pyproject.toml 一致的版本號 {old}。")
        edits[name] = matches[0].span(1)
    head, planned = next_version(root, current, bump)
    target = ".".join(map(str, planned))
    updated = {name: files[name][:start] + target + files[name][end:] for name, (start, end) in edits.items()}
    updated["CHANGELOG.md"] = release_notes(files["CHANGELOG.md"], old, target, head)
    if updated == files:
        return target
    if not write:
        raise ValueError(f"版本應從 {old} 升至 {target}。執行 python tools/versioning.py --write 後一併提交。")
    for name, text in updated.items():
        if text != files[name]:
            (root / name).write_bytes(text.encode("utf-8"))
    return target


def build_version():
    """Local builds prepare the source. CI must build exactly the checked-out commit."""
    write = os.environ.get("GITHUB_ACTIONS") != "true" and not os.environ.get("RELEASE_TAG")
    version = sync_version(write=write)
    print(f"VGHKS-bot {version}", flush=True)
    return version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check without writing (default)")
    mode.add_argument("--write", action="store_true", help="Update the four version files")
    parser.add_argument("--bump", choices=LEVELS, default="auto", help="Minimum impact for uncommitted changes")
    args = parser.parse_args()
    try:
        print("VGHKS-bot", sync_version(write=args.write, bump=args.bump))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
