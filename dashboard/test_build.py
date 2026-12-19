"""Offline checks for the Science dashboard generator."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import build


class Dashboard(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.overlay = Path(temp.name) / "sci"
        self.output = Path(temp.name) / "site"

    def package(self, name, ids="", email=build.MAINTAINER):
        directory = self.overlay / "sci-test" / name
        directory.mkdir(parents=True)
        (directory / "metadata.xml").write_text(f"""
        <pkgmetadata>
          <maintainer><email>sci@gentoo.org</email></maintainer>
          <maintainer><email>{email}</email></maintainer>
          <upstream>{ids}</upstream>
        </pkgmetadata>""")
        for version in ("1.9", "1.10-r2", "9999"):
            (directory / f"{name}-{version}.ebuild").touch()

    def test_selects_comaintained_packages_and_latest_numbered_version(self):
        self.package("other", email="other@example.org")
        github = '<remote-id type="github">user/repo</remote-id>'
        self.package("native", github)
        self.package("python", github + '<remote-id type="pypi">my-project</remote-id>')
        native, python = build.packages(self.overlay)
        self.assertEqual(native["atom"], "sci-test/native")
        self.assertEqual(native["packaged"], "1.10")
        self.assertEqual(native["source"], "github")
        self.assertEqual(python["source"], "pypi")
        self.assertEqual(python["project"], "my-project")

    def test_version_formats(self):
        for local, release, status in [
            ("0.8.1_p1", "0.8.1.post1", "Current"),
            ("1.3.6", "v1.4.0", "Outdated"),
            ("2024.09.2", "Release_2026_09_3", "Outdated"),
            ("1.2", "1.1", "Review"),
            ("1.2", "stable", "Review"),
            ("1.2", None, "Review"),
            (None, "1.2", "Review"),
        ]:
            with self.subTest(local=local, release=release):
                self.assertEqual(build.classify(local, release)[0], status)

    def test_partial_results_remain_visible_and_escaped(self):
        self.package("missing")
        self.package("tag", '<remote-id type="github">user/repo</remote-id>')
        data = {"sci-test/tag": {"version": "<bad>", "url": "javascript:alert(1)"}}
        with patch.object(build, "releases", return_value=data):
            build.build(self.overlay, self.output)
        html = (self.output / "index.html").read_text()
        self.assertIn("No supported upstream ID", html)
        self.assertIn("&lt;bad&gt;", html)
        self.assertNotIn("javascript:", html)
        self.assertEqual(html.count('data-status="Review"'), 2)

    def test_empty_or_failed_checks_do_not_publish(self):
        with patch.object(build, "releases", return_value={}):
            with self.assertRaisesRegex(SystemExit, "No maintained packages"):
                build.build(self.overlay, self.output)
            self.package("test", '<remote-id type="pypi">test</remote-id>')
            with self.assertRaisesRegex(SystemExit, "No upstream results"):
                build.build(self.overlay, self.output)
        self.assertFalse(self.output.exists())
