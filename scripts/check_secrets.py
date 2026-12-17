#!/usr/bin/env python3
"""Fail (exit 1) if any given file contains something that looks like a secret.

usage: check_secrets.py FILE...            scan files
       check_secrets.py --repo DIR         scan tracked + untracked (not ignored) files
       check_secrets.py --staged           scan the staged versions (pre-commit hook)
A line containing "secret-scan: allow" is skipped. Matches are reported by
file, line and kind only; the secret itself is never printed.
"""
import os
import re
import subprocess
import sys

PATTERNS = [
    ("github-token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("jwt-or-cloudflare-token", re.compile(r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("secret-assignment", re.compile(
        r"(?i)\b[A-Z0-9_]*(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY)\b\s*[=:]\s*['\"]?(?=[A-Za-z0-9_\-+/]*\d)"
        r"(?=[A-Za-z0-9_\-+/]*[A-Za-z])[A-Za-z0-9_\-+/]{16,}")),
]
ALLOW = "secret-scan: allow"


def scan_text(name, text):
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if ALLOW in line:
            continue
        for kind, rx in PATTERNS:
            if rx.search(line):
                hits.append(f"{name}:{n}: possible {kind}")
    return hits


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True).stdout


def main(argv):
    hits = []
    if argv[:1] == ["--repo"]:
        root = argv[1]
        for rel in git("ls-files", "-z", "-co", "--exclude-standard", cwd=root).decode().split("\0"):
            path = os.path.join(root, rel)
            if rel and os.path.isfile(path):
                with open(path, "rb") as f:
                    hits += scan_text(rel, f.read().decode("utf-8", "replace"))
    elif argv[:1] == ["--staged"]:
        names = git("diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR").decode().split("\0")
        for rel in filter(None, names):
            hits += scan_text(rel, git("show", f":{rel}").decode("utf-8", "replace"))
    else:
        for path in argv:
            with open(path, "rb") as f:
                hits += scan_text(path, f.read().decode("utf-8", "replace"))
    for h in hits:
        print(h)
    if hits:
        print(f"check_secrets: {len(hits)} possible secret(s); commit blocked. "
              f"Move them out of the repo (e.g. ~/.config/tnotify) or mark a false positive "
              f"with '{ALLOW}'.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
