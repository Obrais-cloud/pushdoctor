#!/usr/bin/env python3
"""pushdoctor-jev — classify a `git push` failure from its error text, with Jev.

The core `pushdoctor` probes your environment (git / gh / ssh) to decide whether a
push will work. This companion works the other way round: give it the *error
output* of a push that already failed — from CI logs, a teammate's paste, or a
shell you cannot probe — and TypeSafe's Jev (System One) returns a typed verdict
(cause + whether a history rewrite is needed + severity), each calibrated.

The judgment lives in the fleet's shared `jevkit` module (in ~/typesafe-mcp), so
pushdoctor, ollaeval, ollarena and the MCP server all ask the SAME classifier.
This file owns only the CLI and rendering. Network dependency: TypeSafe only,
key from $TYPESAFE_API_KEY or ~/typesafe-mcp/.env. Standard library otherwise.

Usage:
    pushdoctor_jev.py --error "remote: error: GH006: Protected branch ..."
    git push 2>&1 | pushdoctor_jev.py            # pipe the failure straight in
    pushdoctor_jev.py --error-file push.log --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def _load_jevkit():
    """Import the shared jevkit (single source of truth for the judgments)."""
    try:
        import jevkit
        return jevkit
    except ImportError:
        p = os.path.expanduser("~/typesafe-mcp")
        if p not in sys.path:
            sys.path.insert(0, p)
        import jevkit
        return jevkit


def render_human(d: dict, sev_max: int) -> None:
    tty = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
    def c(code, s): return f"\033[{code}m{s}\033[0m" if tty else s
    sev_words = ["trivial", "minor", "moderate", "severe"]
    sev_idx = min(round(d["severity_score"]), sev_max)
    print(c("1", "pushdoctor-jev") + c("2", "  (typed diagnosis from error text)"))
    print()
    print(f"  cause      {c('1', d['cause'])}  " + c("2", f"(confidence {d['cause_confidence']:.2f})"))
    print(f"  severity   {sev_words[sev_idx]}  "
          + c("2", f"({d['severity_score']:.2f}/{sev_max}, norm {d['severity_norm']:.2f})"))
    print(f"  rewrite?   {d['needs_history_rewrite']:.2f}  "
          + c("2", "probability a safe fix needs history rewrite/force-push"))
    ranked = sorted(d["cause_probabilities"].items(), key=lambda kv: kv[1], reverse=True)
    if len(ranked) > 1 and ranked[1][1] >= 0.15:
        print(c("2", f"  also considered: {ranked[1][0]} ({ranked[1][1]:.2f})"))
    print()
    print(c("1", "Fix"))
    for f in d["fixes"]:
        print("  " + c("36", f))
    if d["escalate"]:
        print()
        print(c("33", "  ! low confidence — run the full probe:  ") + c("36", "pushdoctor ."))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pushdoctor-jev",
        description="Classify a git push failure from its error text using TypeSafe (Jev).")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--error", help="the git push error text")
    src.add_argument("--error-file", help="read the error text from a file")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    if args.error:
        text = args.error
    elif args.error_file:
        text = open(args.error_file).read()
    else:
        text = sys.stdin.read()
    text = text.strip()
    if not text:
        ap.error("no error text (pass --error, --error-file, or pipe it on stdin)")

    try:
        jevkit = _load_jevkit()
        d = jevkit.classify_push_failure(text)
    except ImportError:
        print("pushdoctor-jev: shared 'jevkit' not found (expected in ~/typesafe-mcp)", file=sys.stderr)
        return 3
    except Exception as e:  # network / API / key errors
        print(f"pushdoctor-jev: {e}", file=sys.stderr)
        return 2

    (print(json.dumps(d, indent=2)) if args.json else render_human(d, jevkit.PUSH_SEV_MAX))
    return 0


if __name__ == "__main__":
    sys.exit(main())
