"""Exercise release summaries against isolated histories without GitHub access."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import release_notes


class ReleaseSummaryTests(unittest.TestCase):
    def test_release_api_reads_all_pages_and_propagates_errors(self):
        pages = [[{"tag_name": "v2.0.0"}], [{"tag_name": "v1.0.0"}]]
        with patch("tools.release_notes.subprocess.check_output", return_value=json.dumps(pages)) as gh:
            self.assertEqual(release_notes.published_releases("owner/repo"), pages[0] + pages[1])
            self.assertIn("--paginate", gh.call_args.args[0])
            gh.side_effect = subprocess.CalledProcessError(1, "gh")
            with self.assertRaises(subprocess.CalledProcessError):
                release_notes.published_releases("owner/repo")

    def test_distinct_changes_survive_repeated_image_format_updates(self):
        current = [("研究報告輸出", f"JPEG 預覽調整 {i}") for i in range(6)]
        current.extend([("研究報告輸出", "以最早勾選日為第 0 週。"), ("研究報告輸出", "可列印時間軸。")])
        text = "\n".join(release_notes.highlights(current, []))
        self.assertIn("第 0 週", text)
        self.assertIn("列印時間軸", text)
        self.assertIn("JPEG 預覽調整 0", text)
        self.assertNotIn("JPEG 預覽調整 5", text)


class ReleaseNotesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.root / "CHANGELOG.md"
        self.releases = self.enterContext(patch.object(release_notes, "published_releases", return_value=[]))
        self.git("init", "--quiet", "-b", "main")

    def git(self, *args):
        subprocess.run(["git", "-c", "core.hooksPath=.git/disabled-hooks",
                        "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args],
                       cwd=self.root, capture_output=True, check=True)

    def commit(self, version, changes):
        (self.root / "pyproject.toml").write_text(
            f'[project]\nname = "example"\nversion = "{version}"\n', encoding="utf-8")
        self.log.write_text("# 版本紀錄\n\n" + changes, encoding="utf-8")
        self.git("add", "--", "pyproject.toml", "CHANGELOG.md")
        self.git("commit", "-m", "feat: PRIVATE_COMMIT_MESSAGE")
        self.git("tag", "v" + version)

    def test_offline_compares_all_sections_to_highest_reachable_previous_version(self):
        # Merging a branch can bring new notes under an already published heading.
        older = "## 6.9.0\n\n- 原有刀表功能。\n"
        previous = "## 6.10.0\n\n- 原有分眼提示。\n\n"
        self.commit("6.9.0", older)
        self.commit("6.10.0", previous + older)
        self.git("tag", "v6.11.9-rc.1")
        self.commit("6.12.1", (
            "## 6.13.0\n\n- 未來版本功能。\n\n"
            "## 6.12.1\n\n- 修正連續匯出時的檔名。\n\n"
            "## 6.12.0\n\n### 影像對照工具\n\n- 逐頁比對影像。\n\n"
            "## 6.11.0\n\n- 逐頁比對影像。\n- IVI 趨勢圖可縮放。\n\n"
            + previous + "- 研討報告可列印。\n\n" + older + "- 新增青光眼分析。\n"
        ))

        notes = release_notes.render_notes(self.root, "6.12.1")
        self.releases.assert_not_called()
        self.assertEqual(notes.count("逐頁比對影像"), 1)
        self.assertIn("分享報告前", notes)
        for text in ("影像對照工具", "新增青光眼分析", "研討報告可列印", "IVI 趨勢圖可縮放", "修正連續匯出"):
            self.assertIn(text, notes)
        for text in ("原有刀表功能", "原有分眼提示", "未來版本功能", "PRIVATE_COMMIT_MESSAGE"):
            self.assertNotIn(text, notes)

    def test_github_uses_publication_time_and_only_reachable_stable_releases(self):
        first = "## 1.0.0\n\n- 已發布的功能。\n"
        second = "## 1.1.0\n\n- 可比較不同日期的報告。\n\n" + first
        self.commit("1.0.0", first)
        self.git("checkout", "-b", "unmerged")
        self.commit("1.9.0", "## 1.9.0\n\n- 未合併功能。\n")
        self.git("checkout", "main")
        self.commit("1.1.0", second)
        self.commit("2.0.0", "## 2.0.0\n\n- 新增檢查欄。\n\n" + second)

        def release(tag, day, *, draft=False, prerelease=False):
            return {"tag_name": tag, "published_at": f"2026-01-{day:02}T12:00:00Z" if day else None,
                    "draft": draft, "prerelease": prerelease}

        for tag in ("v1.2.0", "v1.3.0", "v1.4.0", "v2.1.0"):
            self.git("tag", tag, "v1.1.0")
        self.releases.return_value = [
            release("v1.1.0", 1), release("v1.0.0", 2), release("v1.2.0", 3, draft=True),
            release("v1.3.0", 4, prerelease=True), release("v1.4.0", None), release("v1.9.0", 5),
            release("v2.0.0", 6), release("v2.1.0", 7),
        ]
        notes = release_notes.render_notes(self.root, "2.0.0", repository="owner/repo")
        self.releases.assert_called_once_with("owner/repo")
        self.assertNotIn("已發布的功能", notes)
        self.assertIn("可比較不同日期的報告", notes)
        self.assertIn("新增檢查欄", notes)
        self.assertIn("https://github.com/owner/repo/compare/v1.0.0...v2.0.0", notes)
        for name in ("VGHKS-bot.exe", "VGHKS-bot-ocr.exe",
                     "VGHKS-bot-v2.0.0-windows-x64.zip", "VGHKS-bot-ocr-v2.0.0-windows-x64.zip",
                     "SHA256SUMS.txt"):
            self.assertIn("https://github.com/owner/repo/releases/download/v2.0.0/" + name, notes)

    def test_first_release_supports_a_single_plain_text_section(self):
        self.commit("1.0.0", "## 1.0.0\n\n首次提供報告檢閱。\n")
        notes = release_notes.render_notes(self.root, "1.0.0", repository="owner/repo")
        self.assertIn("首次提供報告檢閱", notes)
        self.assertNotIn("/compare/", notes)
        self.assertNotIn("PRIVATE_COMMIT_MESSAGE", notes)

    def test_long_topic_keeps_major_feature_over_later_minor_updates(self):
        minor = "".join(f"- 調整第 {n} 欄。\n" for n in range(10))
        self.commit("1.1.1", "## 1.1.1\n\n### 欄位管理\n\n" + minor
                    + "\n## 1.1.0\n\n### 欄位管理\n\n- 新增「自訂欄位」。\n")
        notes = release_notes.render_notes(self.root, "1.1.1")
        self.assertEqual(notes.count("欄位管理"), 1)
        self.assertIn("新增「自訂欄位」", notes)
        self.assertIn("調整第 0 欄", notes)
        self.assertNotIn("調整第 9 欄", notes)

    def test_unavailable_published_history_does_not_silently_republish_all_changes(self):
        self.commit("0.9.0", "## 0.9.0\n\n- 初版。\n")
        self.commit("1.1.0", "## 1.1.0\n\n- 新增附件檢閱。\n")
        self.releases.return_value = [
            {"tag_name": tag, "draft": False, "prerelease": False, "published_at": f"2026-01-0{i}T00:00:00Z"}
            for i, tag in enumerate(("v0.9.0", "v1.0.0"), 1)
        ]
        with self.assertRaisesRegex(ValueError, "git fetch --tags"):
            release_notes.render_notes(self.root, "1.1.0", repository="owner/repo")

    def test_invalid_or_uninformative_target_is_not_replaced_with_older_notes(self):
        self.commit("1.0.0", "## 1.0.0\n\n- 舊版本功能。\n")
        for header in ("", "## 1.1.0-next\n\n- 預覽功能。", "## 1.1.0\n\n   ",
                       "## 1.1.0\n- 第一條。\n## 1.1.0\n- 第二條。", "## 1.1.0\n- 修正主程式問題。",
                       "## 1.1.0\n- 舊版本功能。"):
            with self.subTest(header=header):
                self.log.write_text(header + "\n\n## 1.0.0\n\n- 舊版本功能。\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    release_notes.render_notes(self.root, "1.1.0")
