"""Unit tests for pushdoctor_jev — no network. jevkit is monkeypatched.

    python3 -m unittest test_pushdoctor_jev -v
"""
import io
import os
import sys
import json
import unittest

sys.path.insert(0, os.path.expanduser("~/typesafe-mcp"))
import jevkit  # noqa: E402
import pushdoctor_jev  # noqa: E402

CANNED = {
    "cause": "auth", "cause_confidence": 0.95,
    "cause_probabilities": {"auth": 0.95, "other": 0.05},
    "needs_history_rewrite": 0.05, "severity_score": 1.4, "severity_norm": 0.47,
    "severity_confidence": 0.9, "fixes": ["gh auth login -h github.com"],
    "escalate": False, "usage": {"input_tokens": 20},
}


class PushdoctorJevTests(unittest.TestCase):
    def setUp(self):
        self._orig = jevkit.classify_push_failure
        jevkit.classify_push_failure = lambda text: CANNED

    def tearDown(self):
        jevkit.classify_push_failure = self._orig

    def _run(self, argv):
        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            rc = pushdoctor_jev.main(argv)
        finally:
            sys.stdout = old
        return rc, buf.getvalue()

    def test_json_output(self):
        rc, out = self._run(["--json", "--error", "fatal: could not read Username"])
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertEqual(d["cause"], "auth")
        self.assertEqual(d["fixes"], ["gh auth login -h github.com"])

    def test_human_output_mentions_cause_and_fix(self):
        rc, out = self._run(["--error", "boom"])
        self.assertEqual(rc, 0)
        self.assertIn("auth", out)
        self.assertIn("gh auth login", out)

    def test_empty_error_is_rejected(self):
        # argparse .error() raises SystemExit(2)
        with self.assertRaises(SystemExit):
            self._run(["--error", "   "])


if __name__ == "__main__":
    unittest.main()
