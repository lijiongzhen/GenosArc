import json
import re
import unittest
from pathlib import Path

from genosarc import __release__, __version__


class ReleaseMetadataTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]

    def test_package_metadata_matches_runtime_version(self) -> None:
        project = (self.root / "pyproject.toml").read_text()
        version = re.search(r'^version = "([^"]+)"$', project, re.MULTILINE)
        self.assertIsNotNone(version)
        self.assertEqual(version.group(1), __version__)
        self.assertEqual(__version__, "1.0.0rc5")
        self.assertEqual(__release__, "1.0.0-rc5")
        self.assertIn(
            'Repository = "https://github.com/lijiongzhen/GenosArc.git"', project
        )
        self.assertIn(
            '{name = "Jiongzhen Li", email = "lijiongzhen@genomics.cn"}', project
        )
        self.assertIn(
            'license-files = ["LICENSE", "NOTICE-THIRD-PARTY.md"]', project
        )

    def test_runtime_lock_is_machine_readable(self) -> None:
        lock = json.loads(
            (self.root / "environments/muxi-c550-v1-runtime-lock.json").read_text()
        )
        self.assertEqual(lock["format"], "genosarc-runtime-lock-v1")
        self.assertEqual(lock["platform"]["gpu_name"], "MetaX C550")
        self.assertEqual(lock["platform"]["torch"], "2.6.0+metax20251108.683")
        self.assertEqual(
            lock["model"]["asset_set_sha256"],
            "364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0",
        )

    def test_github_ownership_files(self) -> None:
        codeowners = (self.root / ".github/CODEOWNERS").read_text().strip()
        self.assertEqual(codeowners, "* @lijiongzhen")
        citation = (self.root / "CITATION.cff.template").read_text()
        self.assertIn("https://github.com/lijiongzhen/GenosArc", citation)
        self.assertNotIn("github.com/TO_BE_CONFIRMED", citation)

    def test_release_manifest_records_build_tools(self) -> None:
        source = (self.root / "release/make_release_manifest.py").read_text()
        for distribution in ("pip", "setuptools", "wheel"):
            self.assertIn(f'"{distribution}"', source)
        self.assertIn("release/build-requirements.txt", source)
        self.assertIn('"runtime_environment"', source)
        self.assertIn("muxi-c550-rc5-requirements.txt", source)

    def test_rc5_dependency_locks(self) -> None:
        project = (self.root / "pyproject.toml").read_text()
        runtime = (
            self.root / "environments/muxi-c550-rc5-requirements.txt"
        ).read_text()
        build = (self.root / "release/build-requirements.txt").read_text()
        for requirement in (
            "Brotli==1.2.1",
            "filelock==3.20.3",
            "transformers==4.52.4",
        ):
            self.assertIn(f'"{requirement}"', project)
            self.assertIn(requirement, runtime)
        for requirement in (
            "pip==26.2.2",
            "setuptools==84.2.1",
            "wheel==0.48.0",
        ):
            self.assertIn(requirement, build)

    def test_notice_packaging_separates_pending_copyright(self) -> None:
        manifest = (self.root / "MANIFEST.in").read_text()
        self.assertTrue((self.root / "NOTICE-THIRD-PARTY.md").is_file())
        self.assertTrue((self.root / "COPYRIGHT_NOTICE.template").is_file())
        self.assertIn("include NOTICE-THIRD-PARTY.md", manifest)
        self.assertIn("exclude COPYRIGHT_NOTICE.template", manifest)


if __name__ == "__main__":
    unittest.main()
