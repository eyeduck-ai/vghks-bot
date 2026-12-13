"""Exercise release decisions against small, isolated Git histories."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.versioning import sync_version


class VersioningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.files = {
            "pyproject.toml": '[project]\nname = "vghks-bot"\nversion = "1.2.3"\n',
            "vghks_bot/__init__.py": '__version__ = "1.2.3"\n',
            "README.md": "應用程式版本 **1.2.3**\n",
            "CHANGELOG.md": "# 版本紀錄\n\n## 1.2.3\n\n- 初始版本\n",
        }
        self.page = self.root / "vghks_bot/static/bot.html"
        self.page.parent.mkdir(parents=True)
        self.page.write_text('<button data-tool="review">檢閱</button>\n', encoding="utf-8")
        for name, text in self.files.items():
            (self.root / name).write_text(text, encoding="utf-8")
        self.demo = self.root / "vghks_bot/demo.py"
        self.demo.write_text("value = 0\n", encoding="utf-8")
        self.git("init", "--quiet")
        self.git("add", "--", *self.files, "vghks_bot/demo.py", "vghks_bot/static/bot.html")
        self.git("commit", "-m", "initial")
        self.git("tag", "v1.2.3")

    def git(self, *args):
        subprocess.run(["git", "-c", "core.hooksPath=.git/disabled-hooks",
                        "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args],
                       cwd=self.root, check=True, capture_output=True)

    def change(self, message):
        with self.demo.open("a", encoding="utf-8") as stream:
            stream.write("value += 1\n")
        self.git("commit", "-am", message)

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in self.files}

    def test_highest_impact_synchronizes_all_files_once_then_next_fix_bumps_without_tag(self):
        self.change("feat(ivi): add timeline")
        self.change("fix: align chart")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            sync_version(self.root)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(sync_version(self.root, write=True), "1.3.0")
        for name, previous in self.files.items():
            text = (self.root / name).read_text(encoding="utf-8")
            if name == "CHANGELOG.md":
                self.assertEqual(text.count("## 1.3.0"), 1)
                self.assertLess(text.index("## 1.3.0"), text.index("## 1.2.3"))
            else:
                self.assertEqual(text, previous.replace("1.2.3", "1.3.0"))
        prepared = self.snapshot()
        self.assertEqual(sync_version(self.root, write=True), "1.3.0")
        self.assertEqual(self.snapshot(), prepared)
        self.git("commit", "-am", "chore: prepare 1.3.0")
        self.assertEqual(sync_version(self.root), "1.3.0")
        self.change("fix: correct date display")
        self.assertEqual(sync_version(self.root, write=True), "1.3.1")

    def test_breaking_marker_beats_minor_override(self):
        self.change("feat!: replace interface")
        self.assertEqual(sync_version(self.root, write=True, bump="minor"), "2.0.0")

    def test_breaking_change_footer(self):
        self.change("fix: migrate data\n\nBREAKING CHANGE: remove old format")
        self.assertEqual(sync_version(self.root, write=True), "2.0.0")

    def test_docs_and_tests_only_do_not_bump(self):
        for name in ("docs/guide.md", "tests/test_demo.py"):
            path = self.root / name
            path.parent.mkdir()
            path.write_text("# example\n", encoding="utf-8")
            self.git("add", "--", name)
        self.git("commit", "-m", "docs: add guide and examples")
        before = self.snapshot()
        self.assertEqual(sync_version(self.root, write=True), "1.2.3")
        self.assertEqual(self.snapshot(), before)

    def test_uncommitted_runtime_change_defaults_to_patch(self):
        self.demo.write_text("value = 1\n", encoding="utf-8")
        self.assertEqual(sync_version(self.root, write=True), "1.2.4")
        self.assertEqual(sync_version(self.root, write=True), "1.2.4")

    def test_raising_an_uncommitted_bump_keeps_authored_notes_without_phantom_release(self):
        self.demo.write_text("value = 1\n", encoding="utf-8")
        self.assertEqual(sync_version(self.root, write=True), "1.2.4")
        log = self.root / "CHANGELOG.md"
        log.write_text(log.read_text(encoding="utf-8").replace("## 1.2.4", "## 1.2.4\n\n- 影像比較"), encoding="utf-8")
        self.assertEqual(sync_version(self.root, write=True, bump="minor"), "1.3.0")
        notes = log.read_text(encoding="utf-8")
        self.assertNotIn("## 1.2.4", notes)
        self.assertIn("## 1.3.0\n\n- 影像比較", notes)

    def test_untracked_runtime_file_is_included_without_staging(self):
        (self.root / "vghks_bot/new.py").write_text("new = True\n", encoding="utf-8")
        self.assertEqual(sync_version(self.root, write=True), "1.2.4")
        self.git("diff", "--cached", "--exit-code")

    def test_new_advanced_tool_bumps_minor_before_commit(self):
        with self.page.open("a", encoding="utf-8") as stream:
            stream.write('<button data-tool="retina">IVI 分析</button>\n')
        self.assertEqual(sync_version(self.root, write=True), "1.3.0")

    def test_feature_commit_cannot_hide_behind_patch_bump(self):
        self.demo.write_text("value = 1\n", encoding="utf-8")
        self.assertEqual(sync_version(self.root, write=True), "1.2.4")
        self.git("commit", "-am", "feat: add report")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            sync_version(self.root)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(sync_version(self.root, write=True), "1.3.0")

    def test_explicit_minor_keeps_prepared_notes(self):
        self.demo.write_text("value = 1\n", encoding="utf-8")
        log = self.root / "CHANGELOG.md"
        notes = self.files[log.name].replace("## 1.2.3", "## 1.3.0\n\n- 新增比較功能\n\n## 1.2.3")
        log.write_text(notes, encoding="utf-8")
        self.assertEqual(sync_version(self.root, write=True, bump="minor"), "1.3.0")
        self.assertEqual(log.read_text(encoding="utf-8"), notes)
        self.assertEqual(sync_version(self.root), "1.3.0")

    def test_mismatched_runtime_version_never_partially_writes(self):
        self.change("fix: correct date")
        (self.root / "vghks_bot/__init__.py").write_text('__version__ = "1.2.2"\n', encoding="utf-8")
        before = self.snapshot()
        for write in (False, True):
            with self.assertRaises(ValueError):
                sync_version(self.root, write=write)
            self.assertEqual(self.snapshot(), before)
