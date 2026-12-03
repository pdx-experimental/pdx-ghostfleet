"""GhostFleet public export: copy allowlisted files to a new independent root.

Usage:
  python scripts/export_public.py --dest <empty-directory> [--dry-run]

The source is the current project root (parent of scripts/).
Every file copied is verified byte-for-byte against the original.
The script refuses to run if the destination already exists as a non-empty directory.
Staging review: after a dry run, diff the printed file list against the allowlist to
confirm no internal document slipped through before committing to the public root.

Security model (two independent checks):

  1. PATH CHECK — the relative path of the file must not fall under any excluded tree.
     This catches internal/ docs, spikes, live scripts, local binaries, etc.

  2. CONTENT REGEX CHECK — the file content must not contain real local paths or real
     API key patterns.  Uses anchored regexes so short substrings like "D:" inside a
     Windows path string do not create false positives against short variable names.
     Files that deliberately contain fake/example key strings (test fixtures, hook
     scripts that test for the shape of a key) are NOT blocked by content checks —
     only the specific machine-unique values (long enough real keys) are caught.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "public-export.allowlist"

# Relative path prefixes that must never appear in the public export.
# These match against the POSIX relative path of each file.
_EXCLUDED_PATH_PREFIXES = [
    "internal/",
    "scripts/spikes/",
    "scripts/live/",
    ".tools/",
    ".venv/",
]
# Exact segments that must not appear anywhere in the path.
_EXCLUDED_PATH_SEGMENTS = [
    ".ghostfleet",
    "DEVPOST_SUBMISSION",
    "IMPLEMENTATION_PLAN",
]

# Content regexes that flag REAL leaked secrets or machine-specific paths.
# Patterns are compiled with IGNORECASE.
# Intentionally NOT listed here:
#   - short strings like "nvapi-", ".tools/", ".venv/" that appear in comments/tests
#   - ".ghostfleet" that appears in source strings as a directory name
#   - "D:\" which appears in backslash-escaped Windows path strings in docs
_CONTENT_VIOLATIONS: list[tuple[str, str]] = [
    # Real NVIDIA API keys: "nvapi-" + 20+ alphanumeric/dash chars
    ("real NVIDIA key", r"nvapi-[A-Za-z0-9_\-]{20,}"),
    # Real InstaBox keys: "ibk_" + 16+ alphanumeric chars.
    # The global negative lookahead is NOT used here; instead, the per-match
    # check in content_violation() scopes the ibk_test exemption to its one
    # fixture file so the regex catches all matches and we decide per-match.
    ("real InstaBox key", r"\bibk_[A-Za-z0-9]{16,}"),
    # Real Simular Box keys: "cb_" + 20+ alphanumeric chars
    ("real Simular key", r"\bcb_[A-Za-z0-9]{20,}"),
    # Real HuggingFace tokens: "hf_" + 20+ alphanumeric chars
    ("real HF token", r"\bhf_[A-Za-z0-9]{20,}"),
    # Real Cloudflare API tokens: "cfu" + alphanumeric (53 chars total observed)
    ("real Cloudflare token", r"\bcfu[A-Za-z0-9_\-]{20,}"),
    # Real machine paths: Windows absolute paths (backslash and forward-slash forms)
    # covering checkout and user-profile paths that might appear in logs or error strings
    # Uses a directory separator before "ProDocuX" to avoid false positives on the
    # Python package name "prodocux_kernel" which shares the "prodocux" substring.
    ("local machine path (backslash)", r"[A-Za-z]:\\ProDocuX"),
    ("local machine path (backslash user)", r"[A-Za-z]:\\Users\\"),
    ("local machine path (forward slash)", r"[A-Za-z]:/ProDocuX"),
    ("local machine path (forward slash user)", r"[A-Za-z]:/Users/"),
    # Personal email
    ("personal email", r"\b[A-Z0-9._%+-]+@(?!example\.(?:com|org|net)\b)[A-Z0-9.-]+\.[A-Z]{2,}\b"),
    # Account IDs (UUID-like strings associated with known account prefixes)
    ("account org id", r"org_[a-f0-9]{32}"),
]

_COMPILED_VIOLATIONS = [(label, re.compile(pat, re.IGNORECASE)) for label, pat in _CONTENT_VIOLATIONS]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_allowlist() -> list[str]:
    lines = []
    for line in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def path_violation(rel: str) -> str | None:
    """Return a reason string if `rel` is in a forbidden tree, else None."""
    posix = rel.replace("\\", "/")
    for prefix in _EXCLUDED_PATH_PREFIXES:
        if posix.startswith(prefix):
            return f"path starts with excluded prefix '{prefix}'"
    for segment in _EXCLUDED_PATH_SEGMENTS:
        if segment in posix:
            return f"path contains excluded segment '{segment}'"
    return None


def content_violation(path: Path, rel: str = "") -> list[str]:
    """Return a list of human-readable violation descriptions for real leaked data.

    `rel` is the POSIX relative path of the file (used to scope fixture exemptions).
    Read errors are treated as blocks, not silent passes.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        # Fail closed: if we cannot read the file we cannot certify it is clean.
        return [f"unreadable: {exc}"]
    hits = []
    for label, pattern in _COMPILED_VIOLATIONS:
        for m in pattern.finditer(text):
            # Scope the ibk_test fixture exemption to the exact test files that use them.
            # The exemption applies ONLY to individual matches that begin with "ibk_test"
            # AND are in one of the specific fixture files. Other matches in those files are
            # still flagged; matches in any other file are always flagged.
            if label == "real InstaBox key" and m.group(0).startswith("ibk_test"):
                posix_rel = rel.replace("\\", "/")
                if posix_rel in {"tests/unit/test_computers.py", "tests/unit/test_security.py"}:
                    continue  # exempted fixture match in designated fixture files only
            hits.append(label)
            break  # one violation per label is enough to flag this file
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(prog="export_public")
    parser.add_argument("--dest", required=True, help="destination directory (must not exist or be empty)")
    parser.add_argument("--dry-run", action="store_true", help="print the file list without copying")
    args = parser.parse_args()
    dest = Path(args.dest)

    if dest.exists():
        try:
            if any(dest.iterdir()):
                print(f"ERROR: destination {dest} exists and is not empty.", file=sys.stderr)
                return 1
        except PermissionError:
            pass

    allowed = load_allowlist()
    missing: list[str] = []
    copied: list[str] = []
    blocked: list[tuple[str, list[str]]] = []

    for rel in allowed:
        src = ROOT / rel

        # 1. Path check (happens even before the file exists)
        reason = path_violation(rel)
        if reason:
            blocked.append((rel, [f"PATH: {reason}"]))
            continue

        if not src.exists():
            missing.append(rel)
            continue

        # 2. Content check (pass rel for scoped fixture exemptions)
        hits = content_violation(src, rel)
        if hits:
            blocked.append((rel, hits))
            continue

        copied.append(rel)

    if blocked:
        print("EXPORT BLOCKED — forbidden content detected:")
        for rel, hits in blocked:
            print(f"  {rel}: {hits}")
        return 2

    if missing:
        print(f"WARNING: {len(missing)} allowlisted files are absent (not in the working tree):")
        for m in missing[:20]:
            print(f"  {m}")
        if not args.dry_run:
            print("ERROR: absent files block the real export (use --dry-run to audit only).", file=sys.stderr)
            return 4

    print(f"Files to export: {len(copied)}")
    for rel in copied:
        print(f"  {rel}")

    if args.dry_run:
        print(f"\nDRY RUN — {len(copied)} files would be copied to {dest}. Exit 0.")
        return 0

    dest.mkdir(parents=True, exist_ok=True)
    for rel in copied:
        src = ROOT / rel
        dst = dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        if sha256(src) != sha256(dst):
            print(f"ERROR: sha256 mismatch after copy: {rel}", file=sys.stderr)
            return 3

    print(f"\nExported {len(copied)} files to {dest}.")
    print("Next steps: cd to destination, run `git status`, review every file, then `git add` and push.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
