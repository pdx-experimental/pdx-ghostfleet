"""Pack a repository snapshot for a remote computer, and the shell script that runs a job.

Only ordinary source files are packed. Dotfiles, environment files, key material and caches are
never sent, so no credential can reach a worker even if it sits inside the repository folder.
"""

from __future__ import annotations

import io
import re
import shlex
import tarfile
from pathlib import Path

MAX_SNAPSHOT_BYTES = 2_000_000
PROVIDER_KEY = re.compile(r"[a-f0-9]{32}")
_SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".hypothesis", ".ruff_cache",
              "node_modules", ".tools", ".ghostfleet", ".kiro"}
# Match by full filename (case-insensitive). Covers:
#   * any dotfile or file starting with a dot
#   * dangerous extensions (.pem, .key, .p12, .pfx, .p8, .jks, .keystore, .sqlite, .db)
#   * well-known private key files (id_rsa, id_ed25519)
#   * common non-dotfile credential filenames (.env variants, secrets/credentials/token files, JWT)
_SKIP_FILE = re.compile(
    r"""(?xi)
        ^\.                                    # dotfile
      | \.(pem|key|p12|pfx|p8|jks|keystore
             |sqlite3?|db)$                   # dangerous extension
      | ^id_(rsa|ed25519|ecdsa|dsa)           # SSH private keys
      | ^(
            .*\.env                           # any file ending in .env (e.g. config.env, .env.local)
          | .*secret[s]?.*                    # secrets / secret.json / .secrets
          | .*credential[s]?.*               # credentials.json
          | .*token[s]?.*                    # tokens.json / access_token
          | .*password[s]?.*                 # passwords.txt
          | .*api[_-]?key[s]?.*             # api_key / apikeys.json
          | .*private[_-]?key.*             # private_key.pem even without extension
        )$
    """,
    re.IGNORECASE,
)


class PackingError(ValueError):
    pass


def require_provider_key(key: str) -> str:
    """The Engine issues 32 lowercase hex characters. Anything else never reaches a shell or path."""
    if not PROVIDER_KEY.fullmatch(key):
        raise PackingError("provider key has an unexpected format")
    return key


def pack_repo(root: str | Path) -> bytes:
    root = Path(root).resolve()
    if not root.is_dir():
        raise PackingError(f"repository folder not found: {root}")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if any(part in _SKIP_DIRS for part in rel.parts) or not path.is_file() or path.is_symlink():
                continue
            if _SKIP_FILE.search(path.name):
                continue
            info = tar.gettarinfo(str(path), arcname=rel.as_posix())
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            with path.open("rb") as handle:
                tar.addfile(info, handle)
    data = buffer.getvalue()
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise PackingError(f"repository snapshot is {len(data)} bytes; limit is {MAX_SNAPSHOT_BYTES}")
    return data


def job_script(job_dir: str, test_command: str) -> str:
    """Bash script run on the computer. It records `exit_code` last, so its presence means finished.

    `python` is normalized to `python3` so the script works on machines where only `python3`
    is in PATH (InstaBox runs Python 3.13 as `python3`; Simular Box has both).
    """
    d = shlex.quote(job_dir)
    tokens = shlex.split(test_command)
    if tokens and tokens[0] == "python":
        tokens[0] = "python3"
    normalised = shlex.join(tokens)
    return "\n".join([
        "#!/usr/bin/env bash",
        "set -u",
        f"cd {d}",
        "mkdir -p repo && tar -xzf repo.tgz -C repo",
        "cd repo",
        "if ! git apply --whitespace=nowarn ../patch.diff > ../output.txt 2>&1; then",
        "  echo 'patch did not apply' >> ../output.txt; echo 90 > ../exit_code.tmp; mv ../exit_code.tmp ../exit_code",
        "  exit 0",
        "fi",
        f"( {normalised} ) >> ../output.txt 2>&1",
        "echo $? > ../exit_code.tmp && mv ../exit_code.tmp ../exit_code",
        "",
    ])
