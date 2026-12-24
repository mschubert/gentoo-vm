"""Offline checks for the Science dashboard generator."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import build


class Dashboard(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.overlay = Path(temp.name) / "sci"
        self.output = Path(temp.name) / "site"

    def package(self, name, ids="", email=build.MAINTAINER, category="sci-test"):
        directory = self.overlay / category / name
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
        self.assertEqual(html.count("Not scanned"), 2)

    def test_orders_by_package_name_across_categories_and_statuses(self):
        source = '<remote-id type="pypi">test</remote-id>'
        self.package("zeta", source, category="dev-python")
        self.package("alpha", source, category="sci-test")
        self.package("beta")
        data = {
            "dev-python/zeta": {"version": "2.0"},
            "sci-test/alpha": {"version": "1.10"},
        }
        with patch.object(build, "releases", return_value=data):
            build.build(self.overlay, self.output)
        html = (self.output / "index.html").read_text()
        self.assertLess(html.index("/master/sci-test/alpha"), html.index("/master/sci-test/beta"))
        self.assertLess(html.index("/master/sci-test/beta"), html.index("/master/dev-python/zeta"))
        self.assertIn('data-sort="package" aria-sort="ascending"', html)
        self.assertIn('data-status="Outdated" data-status-rank="0"', html)
        self.assertIn('data-status="Review" data-status-rank="1"', html)
        self.assertIn('data-status="Current" data-status-rank="2"', html)

    def test_pkgcheck_results_include_package_and_version_findings(self):
        findings = [
            SimpleNamespace(category="sci-test", package="alpha", version="1.10",
                            level="warning", name="VersionIssue", desc="version warning"),
            SimpleNamespace(category="sci-test", package="alpha",
                            level="error", name="PackageIssue", desc="<bad>"),
            SimpleNamespace(category="sci-test", package="delta",
                            level="warning", name="WarningIssue", desc="check this"),
            SimpleNamespace(category="sci-test", package="gamma",
                            level="style", name="StyleIssue", desc="style note"),
            SimpleNamespace(category="sci-test", package="epsilon",
                            level="info", name="InfoIssue", desc="info note"),
            SimpleNamespace(category="sci-test", package="other",
                            level="warning", name="UnrelatedIssue", desc="ignored"),
        ]
        atoms = ["sci-test/alpha", "sci-test/beta", "sci-test/delta", "sci-test/epsilon", "sci-test/gamma"]
        for atom in atoms:
            self.package(atom.split("/")[1])
        self.package("other", email="other@example.org")
        upstream = {"sci-test/alpha": {"version": "1.10"}}
        with patch.object(build, "releases", return_value=upstream), \
             patch.object(build, "scan", return_value=iter(findings)) as scan:
            build.build(self.overlay, self.output, self.overlay.parent / "gentoo")
        self.assertEqual(scan.call_args.args[0], ["--repo", "science", "--", *atoms])
        self.assertEqual(scan.call_args.kwargs["base_args"][0], "--config")
        html = (self.output / "index.html").read_text()
        self.assertIn('data-sort="qa"', html)
        expected = [("Clean", "current"), ("Note", "current"), ("Warning", "review"), ("Error", "outdated")]
        for rank, (label, color) in enumerate(expected):
            self.assertIn(f'data-qa-rank="{rank}"', html)
            self.assertRegex(html, f'class="dot label {color}" title="[^"]*">{label}</span>')
        self.assertEqual(html.count(">Note</span>"), 2)
        self.assertIn('title="No pkgcheck findings">Clean</span>', html)
        self.assertIn('title="Error · PackageIssue\n&lt;bad&gt;\n\n'
                      'Warning · VersionIssue (1.10)\nversion warning">Error</span>', html)
        self.assertIn("Style · StyleIssue\nstyle note", html)
        self.assertIn("Info · InfoIssue\ninfo note", html)
        self.assertNotIn("<details>", html)
        self.assertNotIn("UnrelatedIssue", html)

    def test_failed_pkgcheck_does_not_publish_clean_results(self):
        self.package("alpha")
        with patch.object(build, "releases", return_value={"sci-test/alpha": {"version": "1.10"}}), \
             patch.object(build, "scan", side_effect=RuntimeError("scan failed")):
            with self.assertRaisesRegex(RuntimeError, "scan failed"):
                build.build(self.overlay, self.output, self.overlay.parent / "gentoo")
        self.assertFalse(self.output.exists())

    def test_empty_or_failed_checks_do_not_publish(self):
        with patch.object(build, "releases", return_value={}):
            with self.assertRaisesRegex(SystemExit, "No maintained packages"):
                build.build(self.overlay, self.output)
            self.package("test", '<remote-id type="pypi">test</remote-id>')
            with self.assertRaisesRegex(SystemExit, "No upstream results"):
                build.build(self.overlay, self.output)
        self.assertFalse(self.output.exists())
