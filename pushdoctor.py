#!/usr/bin/env python3
"""pushdoctor — diagnose why `git push` to a GitHub remote will (or won't) work.

Born from the classic "could not read Username for 'https://github.com': Device
not configured" wall: a push fails and you're left guessing whether it's the
credential helper, an expired `gh` token, an unregistered SSH key, the wrong
remote protocol, or simply that your account lacks write access to the repo.

pushdoctor runs every check in order and prints a verdict plus copy-paste fixes.
Standard library only — no pip install, no API keys.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Optional

# ─── tiny ANSI helper ────────────────────────────────────────────────────────
_USE_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _USE_COLOR else s


def bold(s: str) -> str:
    return _c("1", s)


def dim(s: str) -> str:
    return _c("2", s)


def green(s: str) -> str:
    return _c("32", s)


def red(s: str) -> str:
    return _c("31", s)


def yellow(s: str) -> str:
    return _c("33", s)


def cyan(s: str) -> str:
    return _c("36", s)


OK = green("✓")
BAD = red("✗")
WARN = yellow("!")
INFO = cyan("·")


# ─── shell ───────────────────────────────────────────────────────────────────
def run(
    args: list[str],
    *,
    timeout: float = 15.0,
    env: Optional[dict] = None,
    cwd: Optional[str] = None,
) -> tuple[int, str, str]:
    """Run a command, never raise. Returns (rc, stdout, stderr). rc=124 on timeout,
    rc=127 if the binary is missing."""
    full_env = {**os.environ, **(env or {})}
    try:
        p = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=full_env,
            cwd=cwd,
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s"
    except FileNotFoundError:
        return 127, "", f"{args[0]}: not found"


# ─── model ─────────────────────────────────────────────────────────────────--
@dataclass
class Remote:
    name: str
    url: str
    protocol: str  # https | ssh | other
    host: str = ""
    owner: str = ""
    repo: str = ""

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}" if self.owner and self.repo else ""

    @property
    def is_github(self) -> bool:
        return self.host == "github.com"


@dataclass
class Report:
    repo_path: str
    branch: str = ""
    detached: bool = False
    upstream: Optional[str] = None
    ahead: int = 0
    behind: int = 0
    dirty: int = 0
    unpushed: list[str] = field(default_factory=list)
    remote: Optional[Remote] = None
    findings: list[dict] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)
    can_push: Optional[bool] = None  # True=write confirmed, False=blocked, None=unverified
    auth_reachable: Optional[bool] = None  # creds/anon reach the remote at all
    verdict: str = ""
    jev: Optional[dict] = None  # Jev diagnosis of a real push error (--explain)

    def add(self, level: str, msg: str, detail: str = "") -> None:
        self.findings.append({"level": level, "msg": msg, "detail": detail})

    def fix(self, cmd: str) -> None:
        if cmd not in self.fixes:
            self.fixes.append(cmd)


# ─── remote parsing ────────────────────────────────────────────────────────--
_SSH_SCP = re.compile(r"^(?:ssh://)?(?:git@)?([^/:]+)[:/](.+?)/(.+?)(?:\.git)?/?$")
_HTTPS = re.compile(r"^https?://(?:[^@/]+@)?([^/]+)/(.+?)/(.+?)(?:\.git)?/?$")


def parse_remote(name: str, url: str) -> Remote:
    if url.startswith("http://") or url.startswith("https://"):
        proto = "https"
        m = _HTTPS.match(url)
    elif url.startswith("git@") or url.startswith("ssh://") or ":" in url.split("/")[0]:
        proto = "ssh"
        m = _SSH_SCP.match(url)
    else:
        return Remote(name, url, "other")
    r = Remote(name, url, proto)
    if m:
        r.host, r.owner, r.repo = m.group(1), m.group(2), m.group(3)
    return r


# ─── checks ────────────────────────────────────────────────────────────────--
def collect_repo_state(rep: Report, path: str, remote_name: str) -> bool:
    rc, _, _ = run(["git", "-C", path, "rev-parse", "--is-inside-work-tree"])
    if rc != 0:
        rep.add("bad", "Not a git repository", path)
        return False

    rc, head, _ = run(["git", "-C", path, "symbolic-ref", "--quiet", "--short", "HEAD"])
    if rc == 0:
        rep.branch = head
    else:
        rep.detached = True
        _, sha, _ = run(["git", "-C", path, "rev-parse", "--short", "HEAD"])
        rep.branch = f"(detached @ {sha})"

    rc, up, _ = run(
        ["git", "-C", path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]
    )
    if rc == 0:
        rep.upstream = up
        rc, counts, _ = run(
            ["git", "-C", path, "rev-list", "--left-right", "--count", "@{u}...HEAD"]
        )
        if rc == 0 and "\t" in counts:
            b, a = counts.split("\t")
            rep.behind, rep.ahead = int(b), int(a)
        if rep.ahead:
            _, log, _ = run(
                ["git", "-C", path, "log", "--oneline", "-n", "20", "@{u}..HEAD"]
            )
            rep.unpushed = [l for l in log.splitlines() if l]

    _, st, _ = run(["git", "-C", path, "status", "--porcelain"])
    rep.dirty = len([l for l in st.splitlines() if l])

    rc, url, _ = run(["git", "-C", path, "remote", "get-url", remote_name])
    if rc != 0:
        _, remotes, _ = run(["git", "-C", path, "remote"])
        rep.add(
            "bad",
            f"No remote named '{remote_name}'",
            f"available: {remotes.replace(chr(10), ', ') or 'none'}",
        )
        return True  # repo is valid; just no usable remote for this name
    rep.remote = parse_remote(remote_name, url)
    return True


def check_https_github(rep: Report, path: str) -> None:
    r = rep.remote
    assert r is not None

    # credential helper
    _, helper, _ = run(["git", "-C", path, "config", "--get", "credential.helper"])
    if helper:
        rep.add("info", f"credential.helper = {helper}")
    else:
        rep.add("warn", "No credential.helper configured")

    # gh CLI token
    gh = shutil.which("gh")
    gh_account = None
    gh_token_ok = False
    if gh:
        rc, out, err = run(["gh", "auth", "status"])
        blob = f"{out}\n{err}"
        m = re.search(r"account (\S+)", blob)
        if m:
            gh_account = m.group(1)
        if "invalid" in blob.lower() or "failed to log in" in blob.lower():
            rep.add("bad", f"gh token is INVALID (account {gh_account or '?'})")
            rep.fix("gh auth login -h github.com && gh auth setup-git")
        elif rc == 0 and "Logged in" in blob:
            gh_token_ok = True
            rep.add("ok", f"gh authenticated as {gh_account or '?'}")
        else:
            rep.add("warn", "gh present but auth status unclear", blob.splitlines()[0] if blob.strip() else "")
    else:
        rep.add("info", "gh CLI not installed (optional)")

    # write-permission check via gh API (the part plain git/gh-status won't tell you)
    if gh and gh_token_ok and r.slug:
        rc, out, _ = run(
            ["gh", "repo", "view", r.slug, "--json", "viewerPermission"]
        )
        if rc == 0 and out:
            try:
                perm = json.loads(out).get("viewerPermission", "")
            except json.JSONDecodeError:
                perm = ""
            if perm in ("WRITE", "MAINTAIN", "ADMIN"):
                rep.add("ok", f"{gh_account} has {perm} access to {r.slug}")
                rep.can_push = True  # confirmed write access
            elif perm:
                rep.add(
                    "bad",
                    f"{gh_account} only has {perm} access to {r.slug} — push will be REJECTED",
                )
                rep.can_push = False  # definitive: no write perm overrides any read probe
                rep.fix(f"# ask an admin to grant {gh_account} write access to {r.slug}")
                rep.fix(f"# or push to a fork you own")
        else:
            rep.add("warn", f"could not query permissions for {r.slug}")

    return None


def check_ssh(rep: Report, no_network: bool) -> None:
    r = rep.remote
    assert r is not None
    host = r.host or "github.com"

    keys = []
    ssh_dir = os.path.expanduser("~/.ssh")
    if os.path.isdir(ssh_dir):
        keys = [
            f
            for f in os.listdir(ssh_dir)
            if f.startswith("id_") and not f.endswith(".pub")
        ]
    if keys:
        rep.add("info", f"SSH keys present: {', '.join(sorted(keys))}")
    else:
        rep.add("warn", "No SSH private keys found in ~/.ssh")

    if no_network:
        rep.add("info", "skipping SSH auth probe (--no-network)")
        return

    rc, out, err = run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=8",
            "-T",
            f"git@{host}",
        ],
        timeout=12,
    )
    blob = f"{out}\n{err}"
    m = re.search(r"Hi (\S+?)!.*successfully authenticated", blob, re.S)
    if m:
        who = m.group(1)
        rep.add("ok", f"SSH key authenticates to {host} as {who} (write not verified)")
        rep.auth_reachable = True  # auth works; write perms still repo-dependent
    elif "Permission denied" in blob:
        rep.add("bad", f"SSH key NOT registered with {host} (Permission denied)")
        rep.can_push = False
        rep.auth_reachable = False
        rep.fix(f"cat ~/.ssh/id_ed25519.pub   # then add it at https://{host}/settings/keys")
    else:
        rep.add("warn", f"SSH probe inconclusive", blob.strip().splitlines()[-1] if blob.strip() else "")


def network_read_probe(rep: Report, no_network: bool) -> None:
    """Authoritative read-access probe: can the configured creds reach the remote
    at all? Push needs write, but a failing read means auth is broken regardless."""
    r = rep.remote
    assert r is not None
    if no_network:
        rep.add("info", "skipping network probe (--no-network)")
        return
    rc, out, err = run(
        ["git", "ls-remote", "--heads", r.url],
        timeout=15,
        env={"GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=8"},
    )
    if rc == 0:
        # NOTE: read != write. Public repos allow anonymous read, so a passing
        # ls-remote proves the remote is reachable, NOT that you can push.
        rep.auth_reachable = True
        if rep.remote and rep.remote.protocol == "https":
            rep.add("ok", "remote reachable (ls-remote ok) — note: read access, not proof of write")
        else:
            rep.add("ok", "credentials reach the remote (ls-remote succeeded)")
    else:
        low = err.lower()
        if "could not read username" in low or "terminal prompts disabled" in low or "authentication failed" in low:
            rep.add("bad", "no usable push credentials for the remote", err.splitlines()[0] if err else "")
            rep.can_push = False
            rep.auth_reachable = False
            if r.protocol == "https" and r.is_github:
                rep.fix("gh auth login -h github.com && gh auth setup-git")
                rep.fix(f"# or switch to SSH:  git remote set-url {r.name} git@github.com:{r.slug}.git")
        elif "permission denied" in low:
            rep.add("bad", "auth rejected by remote", err.splitlines()[-1] if err else "")
            rep.can_push = False
        else:
            rep.add("warn", "ls-remote failed", err.splitlines()[-1] if err else f"rc={rc}")


# ─── verdict ───────────────────────────────────────────────────────────────--
def decide(rep: Report) -> None:
    r = rep.remote
    if r is None:
        rep.verdict = "BLOCKED — no usable remote"
        rep.can_push = False
        return
    if rep.detached:
        rep.add("warn", "HEAD is detached — nothing to push from a branch")
        rep.fix("git switch -c <branch>   # create a branch before pushing")
    if rep.upstream is None and not rep.detached:
        rep.add("warn", f"branch '{rep.branch}' has no upstream set")
        rep.fix(f"git push -u {r.name} {rep.branch}")

    if rep.can_push is True:
        if rep.ahead:
            rep.verdict = f"READY — {rep.ahead} commit(s) to push"
        elif rep.upstream is None:
            rep.verdict = "AUTH OK — set an upstream, then push"
        elif rep.behind and not rep.ahead:
            rep.verdict = "AUTH OK — nothing to push (you're behind; pull first)"
        else:
            rep.verdict = "AUTH OK — nothing to push (up to date)"
    elif rep.can_push is False:
        rep.verdict = "BLOCKED — auth/permission problem (see fixes below)"
    elif rep.auth_reachable is True:
        # Remote is reachable but write access is unconfirmed (no valid gh perm
        # check, or anonymous read on a public repo). Push may still be rejected.
        suffix = f" ({rep.ahead} commit(s) waiting)" if rep.ahead else ""
        rep.verdict = "REACHABLE — write access NOT verified; push may be rejected" + suffix
        if rep.remote and rep.remote.is_github:
            rep.fix("gh auth login -h github.com   # then re-run to confirm write access")
    else:
        rep.verdict = "UNKNOWN — couldn't verify auth (offline, or no usable credential)"


# ─── Jev explanation (opt-in, --explain) ────────────────────────────────────-
def explain_with_jev(rep: Report, path: str) -> None:
    """When the deterministic verdict is inconclusive, capture a real push error
    with `git push --dry-run` and let the shared Jev classifier name the cause.
    Lazy-imports jevkit so the core tool stays stdlib/zero-dep unless --explain."""
    r = rep.remote
    if r is None or rep.detached:
        return
    branch = rep.branch
    rc, out, err = run(
        ["git", "-C", path, "push", "--dry-run", r.name, branch],
        timeout=20,
        env={"GIT_TERMINAL_PROMPT": "0",
             "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=8"},
    )
    blob = f"{out}\n{err}".strip()
    if rc == 0:
        rep.add("info", "git push --dry-run succeeded — no error text for Jev to explain")
        return
    try:
        try:
            import jevkit
        except ImportError:
            p = os.path.expanduser("~/typesafe-mcp")
            if p not in sys.path:
                sys.path.insert(0, p)
            import jevkit
        rep.jev = jevkit.classify_push_failure(blob)
    except ImportError:
        rep.add("warn", "--explain needs the shared 'jevkit' (expected in ~/typesafe-mcp)")
    except Exception as e:  # network / API / key
        rep.add("warn", f"--explain: Jev classification failed: {e}")


# ─── rendering ─────────────────────────────────────────────────────────────--
_GLYPH = {"ok": OK, "bad": BAD, "warn": WARN, "info": INFO}


def render_human(rep: Report) -> None:
    r = rep.remote
    print(bold("pushdoctor") + dim(f"  {rep.repo_path}"))
    print()
    print(bold("Repository"))
    print(f"  branch    {rep.branch}")
    if r:
        print(f"  remote    {r.name}  {dim(r.url)}")
        print(f"  protocol  {r.protocol}" + (f"   {r.slug}" if r.slug else ""))
    print(f"  upstream  {rep.upstream or dim('(none)')}")
    state = []
    if rep.ahead:
        state.append(green(f"↑{rep.ahead} ahead"))
    if rep.behind:
        state.append(yellow(f"↓{rep.behind} behind"))
    if rep.dirty:
        state.append(dim(f"{rep.dirty} uncommitted"))
    print(f"  state     {'  '.join(state) if state else dim('clean / in sync')}")
    if rep.unpushed:
        print(bold("\nUnpushed commits"))
        for line in rep.unpushed[:10]:
            print(f"  {dim(line)}")
        if len(rep.unpushed) > 10:
            print(dim(f"  … and {len(rep.unpushed) - 10} more"))

    print(bold("\nChecks"))
    for f in rep.findings:
        g = _GLYPH.get(f["level"], INFO)
        line = f"  {g} {f['msg']}"
        if f["detail"]:
            line += dim(f"  — {f['detail']}")
        print(line)

    print()
    v = rep.verdict
    if v.startswith("READY") or v.startswith("AUTH OK"):
        print(bold("Verdict: ") + green(v))
    elif v.startswith("BLOCKED"):
        print(bold("Verdict: ") + red(v))
    else:
        print(bold("Verdict: ") + yellow(v))

    if rep.fixes:
        print(bold("\nFix"))
        for cmd in rep.fixes:
            print(f"  {cyan(cmd)}")

    if rep.jev:
        j = rep.jev
        conf = j["cause_confidence"]
        print(bold("\nJev diagnosis") + dim("  (from git push --dry-run)"))
        print(f"  cause     {bold(j['cause'])}  " + dim(f"(confidence {conf:.2f})"))
        for cmd in j.get("fixes", []):
            print(f"  {cyan(cmd)}")


def render_json(rep: Report) -> None:
    r = rep.remote
    out = {
        "repo_path": rep.repo_path,
        "branch": rep.branch,
        "detached": rep.detached,
        "upstream": rep.upstream,
        "ahead": rep.ahead,
        "behind": rep.behind,
        "dirty": rep.dirty,
        "unpushed": rep.unpushed,
        "remote": None
        if r is None
        else {
            "name": r.name,
            "url": r.url,
            "protocol": r.protocol,
            "host": r.host,
            "slug": r.slug,
        },
        "findings": rep.findings,
        "can_push": rep.can_push,
        "auth_reachable": rep.auth_reachable,
        "verdict": rep.verdict,
        "fixes": rep.fixes,
        "jev": rep.jev,
    }
    print(json.dumps(out, indent=2))


# ─── main ──────────────────────────────────────────────────────────────────--
def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pushdoctor",
        description="Diagnose why `git push` to a GitHub remote will or won't work.",
    )
    ap.add_argument("path", nargs="?", default=".", help="repo path (default: cwd)")
    ap.add_argument("--remote", default="origin", help="remote name (default: origin)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument(
        "--no-network",
        action="store_true",
        help="skip network probes (offline; auth verdict becomes UNKNOWN)",
    )
    ap.add_argument(
        "--explain",
        action="store_true",
        help="when the verdict is inconclusive, capture a real error via "
             "`git push --dry-run` and classify its cause with Jev (needs jevkit)",
    )
    args = ap.parse_args(argv)

    path = os.path.abspath(os.path.expanduser(args.path))
    rep = Report(repo_path=path)

    if not collect_repo_state(rep, path, args.remote):
        # not a repo
        rep.verdict = "BLOCKED — not a git repository"
        rep.can_push = False
        (render_json if args.json else render_human)(rep)
        return 2

    r = rep.remote
    if r is not None:
        if r.protocol == "https":
            if r.is_github:
                check_https_github(rep, path)
            network_read_probe(rep, args.no_network)
        elif r.protocol == "ssh":
            check_ssh(rep, args.no_network)
            if rep.can_push is None:
                network_read_probe(rep, args.no_network)
        else:
            rep.add("warn", f"unrecognized remote protocol for {r.url}")
            network_read_probe(rep, args.no_network)

    decide(rep)
    if args.explain and rep.verdict.startswith("UNKNOWN"):
        explain_with_jev(rep, path)
    (render_json if args.json else render_human)(rep)
    if rep.can_push is True:
        return 0
    if rep.can_push is False:
        return 1
    # unverified: reachable -> 0 (auth works, write caveat); offline/unknown -> 1
    return 0 if rep.auth_reachable else 1


if __name__ == "__main__":
    sys.exit(main())
