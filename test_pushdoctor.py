#!/usr/bin/env python3
"""Smoke tests for pushdoctor — stdlib unittest, no network required.

Run:  python3 test_pushdoctor.py
"""
import os
import subprocess
import tempfile
import unittest

import pushdoctor as pd


class TestParseRemote(unittest.TestCase):
    def test_https(self):
        r = pd.parse_remote("origin", "https://github.com/owner/repo.git")
        self.assertEqual((r.protocol, r.host, r.owner, r.repo), ("https", "github.com", "owner", "repo"))
        self.assertEqual(r.slug, "owner/repo")
        self.assertTrue(r.is_github)

    def test_https_no_suffix(self):
        r = pd.parse_remote("origin", "https://github.com/owner/repo")
        self.assertEqual(r.repo, "repo")

    def test_ssh_scp(self):
        r = pd.parse_remote("origin", "git@github.com:owner/repo.git")
        self.assertEqual((r.protocol, r.host, r.owner, r.repo), ("ssh", "github.com", "owner", "repo"))

    def test_ssh_url(self):
        r = pd.parse_remote("origin", "ssh://git@gitlab.com/owner/repo.git")
        self.assertEqual((r.protocol, r.host, r.owner), ("ssh", "gitlab.com", "owner"))
        self.assertFalse(r.is_github)

    def test_other(self):
        r = pd.parse_remote("origin", "/local/path/repo")
        self.assertEqual(r.protocol, "other")


class TestVerdict(unittest.TestCase):
    def _rep(self, **kw):
        rep = pd.Report(repo_path="/x")
        rep.remote = pd.parse_remote("origin", "https://github.com/o/r.git")
        rep.branch = "main"
        rep.upstream = "origin/main"
        for k, v in kw.items():
            setattr(rep, k, v)
        return rep

    def test_ready(self):
        rep = self._rep(can_push=True, ahead=2)
        pd.decide(rep)
        self.assertTrue(rep.verdict.startswith("READY"))

    def test_blocked(self):
        rep = self._rep(can_push=False)
        pd.decide(rep)
        self.assertTrue(rep.verdict.startswith("BLOCKED"))

    def test_unknown_offline(self):
        rep = self._rep(can_push=None)
        pd.decide(rep)
        self.assertTrue(rep.verdict.startswith("UNKNOWN"))

    def test_no_upstream_suggests_fix(self):
        rep = self._rep(can_push=True, upstream=None)
        pd.decide(rep)
        self.assertTrue(any("push -u" in f for f in rep.fixes))


class TestCli(unittest.TestCase):
    def test_not_a_repo_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            rc = subprocess.run(
                ["python3", "pushdoctor.py", d],
                cwd=os.path.dirname(__file__),
                capture_output=True,
            ).returncode
            self.assertEqual(rc, 2)

    def test_offline_repo_exit_1_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "-C", d, "init", "-q"], check=True)
            subprocess.run(
                ["git", "-C", d, "remote", "add", "origin", "https://github.com/o/r.git"],
                check=True,
            )
            rc = subprocess.run(
                ["python3", "pushdoctor.py", d, "--no-network"],
                cwd=os.path.dirname(__file__),
                capture_output=True,
            ).returncode
            self.assertEqual(rc, 1)  # UNKNOWN -> non-zero


if __name__ == "__main__":
    unittest.main(verbosity=2)
