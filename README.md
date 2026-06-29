# pushdoctor

Diagnose **why `git push` to a GitHub remote will (or won't) work** — before you
hit the wall, and with the exact fix when you do.

Born from the all-too-familiar:

```
fatal: could not read Username for 'https://github.com': Device not configured
```

…where the real cause could be any of: an unconfigured credential helper, an
**expired `gh` token**, an **SSH key that was never registered**, the wrong
remote protocol, or — the sneaky one — an account that authenticates fine but
**doesn't have write access to the repo**. `git` won't tell you which. `pushdoctor` does.

Pure Python 3 standard library. No `pip install`, no API keys, no config.

## Usage

```bash
python3 pushdoctor.py [path] [--remote origin] [--json] [--no-network]
```

- `path` — repo to inspect (default: current directory)
- `--remote` — remote name to check (default: `origin`)
- `--json` — machine-readable output (for scripts / CI)
- `--no-network` — skip the live auth probes (offline; verdict becomes `UNKNOWN`)

Install as a command:

```bash
chmod +x pushdoctor.py
ln -s "$PWD/pushdoctor.py" /usr/local/bin/pushdoctor   # or anywhere on $PATH
pushdoctor ~/some/repo
```

## What it checks

| Area        | Checks |
|-------------|--------|
| Repository  | is-a-repo, current branch (or detached), remote URL + parsed `host/owner/repo`, protocol (https/ssh) |
| Local state | upstream tracking, ahead/behind counts, list of unpushed commits, uncommitted changes |
| HTTPS auth  | `credential.helper`, `gh` install + **token validity** + active account, and **`viewerPermission`** — whether your account actually has WRITE/MAINTAIN/ADMIN on the repo |
| SSH auth    | private keys present, live `ssh -T git@host` identity probe (registered? as whom?) |
| Network     | authoritative `git ls-remote` read probe with prompts disabled |
| Verdict     | `READY` / `AUTH OK` / `BLOCKED` / `UNKNOWN` + copy-paste fix commands |

## Exit codes

| Code | Meaning |
|------|---------|
| `0`  | push should work (`READY` / `AUTH OK`) |
| `1`  | blocked, or auth couldn't be verified (`BLOCKED` / `UNKNOWN`) |
| `2`  | not a git repository |

Usable as a CI gate: `pushdoctor --no-network` to lint repo state, or a real
preflight before an automated push.

## Example

```
$ pushdoctor ~/work/some-fork

pushdoctor  /Users/me/work/some-fork

Repository
  branch    main
  remote    origin  https://github.com/upstream-org/project.git
  protocol  https   upstream-org/project
  upstream  origin/main
  state     ↑2 ahead

Unpushed commits
  39e8b33 chore(deps): bump vitest to v3
  ac07662 v2 fixes: model catalog + test + security

Checks
  · credential.helper = osxkeychain
  ✓ gh authenticated as me
  ✗ me only has READ access to upstream-org/project — push will be REJECTED
  ✓ credentials reach the remote (ls-remote succeeded)

Verdict: BLOCKED — auth/permission problem (see fixes below)

Fix
  # ask an admin to grant me write access to upstream-org/project
  # or push to a fork you own
```

That READ-access line is the one `git push` makes you discover by failing.

## Notes

- The permission check uses `gh` (GitHub CLI) when it's installed and authed;
  without `gh` you still get protocol/credential/SSH/read-probe diagnosis.
- A green verdict means *auth reaches the remote and (if checkable) you have
  write perms* — it can't guarantee a clean fast-forward; pull if you're behind.
- Read-only: pushdoctor never writes to your repo, never pushes, never touches
  credentials. It only runs `git`, `gh auth status`, `gh repo view`, and a
  batch-mode `ssh -T`.

## Why

Built in a YOLO session right after a real push got blocked across a Tailscale
fleet — three separate auth failures stacked (keychain couldn't prompt in a
non-TTY SSH session, the `gh` token was expired, and the SSH key wasn't
registered) on top of a read-only collaborator account. Diagnosing it by hand
took a dozen commands. This is that diagnosis, in one.
