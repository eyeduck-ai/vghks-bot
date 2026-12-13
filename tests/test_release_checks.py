import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tools import verify_bundle
from tools.verify_repository import (
    UNSTAGED_PUBLIC_ASSETS,
    bundled_static_assets,
    check_biometry_installation,
    check_contents,
    check_core_installation,
    check_metadata,
    check_paths,
    check_sdk_installation,
    source_paths,
    tracked_directory,
)


class ReleaseBoundaryTests(unittest.TestCase):
    def test_installed_sheet_core_has_the_exact_pinned_provenance(self):
        revision = check_core_installation()
        self.assertEqual(len(revision), 40)
        invalid = Mock()
        invalid.read_text.return_value = json.dumps({"url": "https://github.com/eyeduck-ai/op_spreadsheet.git",
            "subdirectory": "packages/python", "vcs_info": {"vcs": "git", "commit_id": "0" * 40}})
        with patch("tools.verify_repository.importlib.metadata.distribution", return_value=invalid):
            with self.assertRaisesRegex(ValueError, "sheet-core.*pinned commit"):
                check_core_installation()

    def test_runtime_files_cannot_be_committed_under_different_directories(self):
        for name in ("archive/accounts.sqlite3", "archive/clinical.sqlite3-wal", "copy/VGHKS-bot-data/database.json",
                     ".local/legacy-docs/report.md", "dist/VGHKS-bot.exe", ".env.production", "keys/service-account-real.json",
                     "captures/session.har", "captures/diagnostics.jsonl", "release/old-build.zip", "defaults.private.json",
                     "custom-data/.instance.json",
                     ".playwright-cli/page.yml", ".ruff_cache/check", "output/playwright/patient.png"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_paths([name])
        check_paths(["docs/USER_GUIDE.md", "vghks_bot/defaults.json", ".github/workflows/windows.yml"])

    def test_release_tag_must_match_both_project_versions(self):
        version = check_metadata()
        self.assertEqual(check_metadata(tag="v"+version), version)
        with self.assertRaises(ValueError):
            check_metadata(tag="v0.0.0")

    def test_release_metadata_rejects_mismatched_public_version_documents(self):
        version = check_metadata()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
            readme = root / "README.md"
            readme.write_text("版本 **0.0.0**\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"README\.md"):
                check_metadata(root)
            readme.write_text(f"版本 **{version}**\n", encoding="utf-8")
            (root / "CHANGELOG.md").write_text("## 0.0.0\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"CHANGELOG\.md"):
                check_metadata(root)

    def test_installed_sdk_matches_the_pinned_git_commit(self):
        revision = check_sdk_installation()
        self.assertEqual(len(revision), 40)

    def test_windows_file_and_product_versions_require_matching_strings_and_numbers(self):
        strings = {b"FileVersion": b"6.23.1", b"ProductVersion": b"6.23.1"}
        fixed = Mock(FileVersionMS=6 << 16 | 23, FileVersionLS=1 << 16,
                     ProductVersionMS=6 << 16 | 23, ProductVersionLS=1 << 16)
        with patch("pefile.PE") as reader:
            pe = reader.return_value.__enter__.return_value
            pe.FileInfo = [[Mock(Key=b"StringFileInfo", StringTable=[Mock(entries=strings)])]]
            pe.VS_FIXEDFILEINFO = [fixed]
            verify_bundle.verify_windows_version("synthetic.exe", "6.23.1")
            for field in ("FileVersion", "ProductVersion"):
                with self.subTest(field=field), patch.dict(strings, {field.encode(): b"6.23.0"}):
                    with self.assertRaisesRegex(ValueError, field):
                        verify_bundle.verify_windows_version("synthetic.exe", "6.23.1")
                with self.subTest(field=field), patch.object(fixed, field + "LS", 0):
                    with self.assertRaisesRegex(ValueError, field):
                        verify_bundle.verify_windows_version("synthetic.exe", "6.23.1")
            pe.FileInfo = []
            with self.assertRaisesRegex(ValueError, "FileVersion"):
                verify_bundle.verify_windows_version("synthetic.exe", "6.23.1")

    def test_installed_biometry_parser_matches_the_pinned_git_commit(self):
        self.assertEqual(len(check_biometry_installation()), 40)

    def test_bundle_verifies_both_ocr_weights(self):
        model = "ppocr-v6-small"
        base = f"vghks_bot/biometry_models/{model}"
        artifacts = {role: {"filename": f"{role}.onnx", "sha256": hashlib.sha256(role.encode()).hexdigest()}
                     for role in ("det", "rec")}
        registry = {"models": {model: {"artifacts": artifacts}}}
        files = {f"{base}/{item['filename']}": role.encode() for role, item in artifacts.items()}
        with patch.object(verify_bundle, "load_manifest", return_value=registry):
            self.assertEqual(verify_bundle.verify_ocr_models(files, files.__getitem__),
                             {item["filename"]: item["sha256"] for item in artifacts.values()})
            detector = f"{base}/det.onnx"
            with self.assertRaisesRegex(ValueError, "file names"):
                verify_bundle.verify_ocr_models(files.keys() - {detector}, files.__getitem__)
            files[detector] = b"corrupt weight"
            with self.assertRaisesRegex(ValueError, "differs from the pinned manifest.*det.onnx"):
                verify_bundle.verify_ocr_models(files, files.__getitem__)
            self.assertEqual(verify_bundle.verify_ocr_models([], files.__getitem__, variant="lite"), {})
            for unexpected in (detector, "rapidocr/models/accidental.onnx"):
                with self.subTest(unexpected=unexpected), self.assertRaisesRegex(ValueError, "expected variant"):
                    verify_bundle.verify_ocr_models([unexpected], files.__getitem__, variant="lite")

    def test_pdf_profiles_check_native_assets_and_pyz_modules(self):
        native = ["pypdfium2_raw/pdfium.dll", "PIL/_imaging.pyd"]
        modules = ["biometry_parser.client", "pypdfium2._library_scope", "pydantic.main", "psutil"]
        verify_bundle.verify_pdf_packages([], [], "basic")
        verify_bundle.verify_pdf_packages(native, modules, "lite")
        with self.assertRaisesRegex(ValueError, "Unexpected.*pypdfium2_raw"):
            verify_bundle.verify_pdf_packages(native, [], "basic")
        with self.assertRaisesRegex(ValueError, "Unexpected.*numpy"):
            verify_bundle.verify_pdf_packages([*native, "numpy.libs/openblas.dll"], modules, "lite")
        with self.assertRaisesRegex(ValueError, "Unexpected.*rapidocr"):
            verify_bundle.verify_pdf_packages(native, [*modules, "rapidocr.main"], "lite")
        with self.assertRaisesRegex(ValueError, "Missing.*onnxruntime"):
            verify_bundle.verify_pdf_packages(native, modules, "full")

    def test_same_sdk_version_cannot_hide_a_stale_commit_or_missing_provenance(self):
        revision = check_sdk_installation()
        valid = {"url": "https://github.com/eyeduck-ai/vghks-sdk.git",
                 "vcs_info": {"vcs": "git", "commit_id": revision}}
        values = [None, "invalid JSON", "[]", json.dumps({**valid, "vcs_info": []}),
                  json.dumps({**valid, "url": "https://example.invalid/another-sdk.git"}),
                  json.dumps({**valid, "vcs_info": {"vcs": "git", "commit_id": "0" * 40}})]
        for value in values:
            installed = Mock(version="0.23.5")
            installed.read_text.return_value = value
            with self.subTest(provenance=value), patch(
                    "tools.verify_repository.importlib.metadata.distribution", return_value=installed):
                with self.assertRaisesRegex(ValueError, "SDK|vghks-sdk"):
                    check_sdk_installation()

    def test_unstaged_sources_are_checked_without_including_ignored_private_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True, capture_output=True)
            (root / ".gitignore").write_text(".local/\n", encoding="utf-8")
            (root / "README.md").write_text("Synthetic repository", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=root, check=True, capture_output=True)
            (root / ".local").mkdir()
            (root / ".local" / "private.txt").write_text("synthetic local data", encoding="utf-8")
            (root / "new_module.py").write_text("value = 1\n", encoding="utf-8")
            paths = source_paths(root)
            self.assertIn("new_module.py", paths)
            self.assertNotIn(".local/private.txt", paths)
            check_contents(root, paths)
            # Deliberately invalid synthetic key material in an untracked source.
            (root / "new_module.py").write_text(
                "-----BEGIN PRIVATE KEY-----\n" + "A" * 32, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Private key material.*new_module.py"):
                check_contents(root, source_paths(root))

    def test_package_allowlist_and_bundle_validation_reject_local_files_and_private_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True, capture_output=True)
            (root / ".gitignore").write_text("service-account*.json\n", encoding="utf-8")
            static = root / "vghks_bot/static"
            static.mkdir(parents=True)
            script = static / "app.js"
            script.write_text("'use strict';", encoding="utf-8")
            subprocess.run(["git", "add", "vghks_bot/static/app.js"], cwd=root, check=True, capture_output=True)
            (static / "draft.js").write_text("// not staged", encoding="utf-8")
            (static / "service-account-synthetic.json").write_text("{}", encoding="utf-8")
            additional = [static / name for name in UNSTAGED_PUBLIC_ASSETS]
            for path in additional:
                path.write_text("/* synthetic */", encoding="utf-8")
            self.assertEqual(tracked_directory("vghks_bot/static", root=root), [script])
            self.assertEqual(bundled_static_assets(root), sorted([script, *additional]))
            base = {path.relative_to(root).as_posix(): path.read_bytes() for path in [script, *additional]}
            base["vghks_bot/defaults.json"] = b'{"username":"", "password":"synthetic"}'
            for files, error in (
                ({**base, "vghks_bot/static/service-account-synthetic.json": b"{}"}, "static file names"),
                (base, "login defaults must be blank"),
            ):
                archive = Mock(toc=files)
                archive.extract.side_effect = files.__getitem__
                with (self.subTest(error=error),
                      patch.object(verify_bundle, "CArchiveReader", return_value=archive),
                      patch.object(verify_bundle, "check_sdk_installation", return_value="0" * 40),
                      patch.object(verify_bundle, "check_core_installation", return_value="1" * 40),
                      patch.object(verify_bundle, "check_biometry_installation", return_value="2" * 40),
                      self.assertRaisesRegex(ValueError, error)):
                    verify_bundle.verify(root / "synthetic.exe", root=root)
            (static / "cataract-biometry-review.css").write_text(
                "-----BEGIN PRIVATE KEY-----\n" + "A" * 32, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"Private key material.*cataract-biometry-review\.css"):
                bundled_static_assets(root)
