"""Summarize public changelog entries since the previous stable release."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import tomllib
from collections import defaultdict
from pathlib import Path

from tools.release_variants import VARIANTS
from tools.versioning import DEFAULT_SUMMARIES, NUMBER, ROOT, git, parts

# Existing changelogs are flat. An explicit ### heading always takes precedence.
TOPICS = (
    ("研討報告輸出", r"研討報告|研究報告|單檔網頁|匯出網頁|遮蔽影像|兩種報告"),
    ("IVI 分析與共用檢閱", r"IVI|視網膜|兩種趨勢圖"),
    ("青光眼分析", r"青光眼|Pachometry|眼壓|慢箋"),
    ("白內障分析", r"白內障|人工水晶體"),
    ("刀表與排程", r"刀表|手術排程|日曆"),
    ("病歷檢閱", r"病歷檢閱|歷次病歷"),
    ("薪資與業績", r"薪資|業績"),
)
# Leave space for other capabilities when one change spans several internal builds.
FACETS = (r"JPEG|WebP|PNG", r"相對週數|第 0 週", r"列印", r"日期滑軌", r"縮放|放大視窗",
          r"檢查欄|日期欄|欄頭|固定在左欄", r"藥物機轉|高滲透壓", r"手動補登")
MAX_PER_TOPIC = 5


def published_releases(repository):
    """Use the release inventory, including older pages, not just Git tags or /latest."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository, re.ASCII):
        raise ValueError("請指定 owner/repo 格式的 GitHub 專案名稱。")
    pages = subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", f"repos/{repository}/releases?per_page=100"],
        encoding="utf-8",
    )
    return [item for page in json.loads(pages) for item in page]


def previous_tag(root, version, repository):
    target = parts(version)
    if not repository and not (root / ".git").exists():
        return None  # Standalone packaging from a source snapshot.
    tags = {tag for tag in git(root, "tag", "--merged", "HEAD", "--list", "v*").splitlines()
            if re.fullmatch("v" + NUMBER, tag) and parts(tag[1:]) < target}
    if not repository:
        return max(tags, key=lambda tag: parts(tag[1:]), default=None)

    releases = [r for r in published_releases(repository)
                if not r["draft"] and not r["prerelease"] and r["published_at"]
                and re.fullmatch("v" + NUMBER, r["tag_name"]) and parts(r["tag_name"][1:]) < target]
    if not releases:
        return None
    # A missing local tag is not evidence that its release belongs to another branch.
    local = set(git(root, "tag", "--list", "v*").splitlines())
    for release in sorted(releases, key=lambda r: (r["published_at"], parts(r["tag_name"][1:])), reverse=True):
        tag = release["tag_name"]
        if tag in tags:
            return tag
        if tag not in local:
            raise ValueError(f"本機缺少正式版標籤 {tag}，請先執行 git fetch --tags。")
    raise ValueError("找不到可追溯的上一個正式版，請確認 Git 歷史與標籤完整。")


def entries(text, version):
    """Read versioned Markdown bullets, preserving continued lines and optional topic headings."""
    sections = re.split(r"(?m)^## (.+?)[ \t\r]*$", text)
    titles = sections[1::2]
    if titles.count(version) != 1:
        raise ValueError(f"CHANGELOG.md 必須有唯一的 {version} 章節。")
    for title, body in zip(titles, sections[2::2], strict=True):
        if not re.fullmatch(NUMBER, title) or parts(title) > parts(version):
            continue
        topic = ""
        items = []
        for line in body.splitlines():
            if line.startswith("### "):
                topic = line[4:].strip()
            elif line.startswith(("- ", "* ")):
                items.append((topic, line[2:].strip()))
            elif items and line.startswith(("  ", "\t")) and line.strip():
                items[-1] = (items[-1][0], items[-1][1] + "\n" + line)
        if not items and body.strip() and not body.lstrip().startswith("#"):
            items = [("", body.strip())]
        if title == version and not any(note for _, note in items):
            raise ValueError(f"CHANGELOG.md 的 {version} 章節缺少更新說明。")
        # In older flat sections only the first bullet may name the tool.
        context = "其他更新"
        for heading, note in items:
            topic = heading or infer_topic(note) or context
            yield topic, note
            if not topic.startswith("其他"):
                context = topic


def infer_topic(note):
    if note.startswith("修正"):
        return "其他修正"
    subject = note.split("。", 1)[0]
    for title, keywords in TOPICS:
        if re.search(keywords, subject, re.I):
            return title
    return ""


def featured(note):
    return note.startswith(("**", "新增「", "不相容", "重大變更"))


def select_notes(notes):
    """Keep explicit highlights, then cover distinct changes before repeated details."""
    important, selected, details = [], [], []
    covered = set()
    for note in notes:
        if featured(note):
            important.append(note)
            continue
        facet = next((pattern for pattern in FACETS if re.search(pattern, note)), None)
        if (facet and facet in covered) or note.startswith(("單機檢閱器", "單機版")):
            details.append(note)
        else:
            selected.append(note)
            covered.add(facet)
    return (important + selected + details)[:MAX_PER_TOPIC]


def highlights(current, previous):
    # Parallel work can add entries under an already released version number.
    # Compare the actual notes, independent of section number or line wrapping.
    seen = {" ".join(note.split()) for _, note in previous}
    groups = defaultdict(list)
    for topic, note in current:
        key = " ".join(note.split())
        if not key or key in seen or key in DEFAULT_SUMMARIES:
            continue
        seen.add(key)
        groups[topic].append(note)
    if not groups:
        raise ValueError("沒有新的公開更新說明，請在 CHANGELOG.md 補上具體變更。")

    # Preserve CHANGELOG order within each priority level, newest entries first.
    for topic, notes in sorted(groups.items(), key=lambda pair: (
        pair[0].startswith("其他"), not any(map(featured, pair[1]))
    )):
        yield f"## {topic}"
        yield "\n".join("- " + note for note in select_notes(notes))


def render_notes(root: Path, version: str, *, repository: str | None = None) -> str:
    tag = "v" + version
    base = previous_tag(root, version, repository)
    changes = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    previous = entries(git(root, "show", f"refs/tags/{base}:CHANGELOG.md"), base[1:]) if base else []
    blocks = [f"以下整理從 {base} 到 {tag} 的主要更新。" if base else f"{tag} 主要更新"]
    blocks.extend(highlights(entries(changes, version), previous))
    if any("研討報告" in text or "研究報告" in text for text in blocks):
        blocks.append("**分享報告前請檢查影像。** 照片與 PDF 頁面仍可能包含姓名或條碼，必要時請先使用「遮蔽影像」。")

    url = f"https://github.com/{repository}" if repository else ""

    def download(label, name):
        return f"[{label}]({url}/releases/download/{tag}/{name})" if url else f"{label} `{name}`"

    lite, ocr = VARIANTS
    blocks.extend([
        "## 下載與更新（Windows x64）",
        "| 版本 | 下載 | 適用情境 |\n| --- | --- | --- |\n"
        f"| 標準版 | {download('EXE', lite.executable)} · {download('ZIP', lite.archive(version))} "
        "| PDF 預覽、比較與文字型 PDF 數據擷取 |\n"
        f"| OCR 版 | {download('EXE', ocr.executable)} · {download('ZIP', ocr.archive(version))} "
        "| 含標準版功能，可離線擷取掃描 PDF、IVI 九區厚度、青光眼 RNFL 與 VF 指標 |",
        "兩版 ZIP 均附操作文件、第三方授權與合成測試結果。更新時請先關閉舊程式，再更換 EXE，"
        "**保留完整的 `VGHKS-bot-data` 資料夾**。院內查詢需連線院內網路。日曆監控由獨立的 `vghks-sheet2cal` 提供。",
    ])
    links = [download("檔案校驗碼", "SHA256SUMS.txt")]
    if url:
        links.append(f"[完整版本紀錄]({url}/blob/{tag}/CHANGELOG.md)")
        if base:
            links.append(f"[比較 {base} 與 {tag}]({url}/compare/{base}...{tag})")
    return "\n\n".join([*blocks, " · ".join(links)]) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github", metavar="OWNER/REPO", help="查詢正式 Release 並產生下載連結")
    parser.add_argument("--output", type=Path, help="輸出 Markdown 檔案，預設顯示在終端機")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    notes = render_notes(ROOT, version, repository=args.github)
    if args.output:
        args.output.write_text(notes, encoding="utf-8")
    else:
        print(notes, end="")


if __name__ == "__main__":
    main()
