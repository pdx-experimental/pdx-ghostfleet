"""Allowed test commands. The set is frozen at process start, never at agent request time.

A command must follow the strict pattern:
  python [-m] (unittest discover [...] | pytest [...])
  python3 [-m] ...
  pytest [...]

Shell metacharacters are rejected. The runner must be `python`, `python3` or `pytest`
exactly (not any file that merely ends with those names). When the runner is `python` or
`python3`, the next token must be `-m` and the module must be `unittest` or `pytest`.
"""

from __future__ import annotations

import re
import shlex

_SHELL_CHARS = re.compile(r"[|;&`$<>!(){}\[\]\\'\"*?~\n\r]")
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_./:@=-]+$")

# Exactly these runners, nothing that merely ends with the name.
_PYTHON_RUNNERS = {"python", "python3"}
_DIRECT_RUNNERS = {"pytest"}
_ALLOWED_MODULES = {"unittest", "pytest"}

_ALLOWED_FLAGS = frozenset({
    # unittest discover
    "-s", "--start-directory",
    "-t", "--top-level-directory",
    "-p", "--pattern",
    # pytest safe subset
    "-q", "--quiet",
    "-v", "--verbose",
    "-x", "--exitfirst",
    "--no-header",
    # -m is already consumed as the module flag
})


class InvalidTestCommand(ValueError):
    """The test command is not in the allowed safe subset."""


def validate_test_command(command: str) -> str:
    """Raise `InvalidTestCommand` unless the command matches the strict allowed pattern.

    Allowed examples:
        python -m unittest discover -s tests -t .
        python3 -m pytest -q --no-header
        pytest -q --no-header
    """
    if _SHELL_CHARS.search(command):
        raise InvalidTestCommand(
            f"test command contains shell metacharacters: {command!r}"
        )
    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        raise InvalidTestCommand(f"test command could not be parsed: {exc}") from exc
    if not tokens:
        raise InvalidTestCommand("test command is empty")

    runner, rest = tokens[0], tokens[1:]
    # Reject anything that merely ends with a valid runner name (e.g. "evil_python").
    if runner in _PYTHON_RUNNERS:
        # Must be followed by -m <module>
        if len(rest) < 2 or rest[0] != "-m" or rest[1] not in _ALLOWED_MODULES:
            raise InvalidTestCommand(
                f"after {runner!r} expected '-m unittest' or '-m pytest', got: {rest[:2]!r}"
            )
        rest = rest[2:]
    elif runner in _DIRECT_RUNNERS:
        pass  # bare pytest is allowed; flags follow
    else:
        raise InvalidTestCommand(
            f"runner {runner!r} is not allowed; use python, python3 or pytest"
        )

    for token in rest:
        if token.startswith("-"):
            # For flags with values (--tb=short, --rootdir=…), extract the base flag.
            base = token.split("=", 1)[0] if "=" in token else token
            if base not in _ALLOWED_FLAGS:
                raise InvalidTestCommand(
                    f"flag {token!r} is not in the allowed set: {sorted(_ALLOWED_FLAGS)}"
                )
        else:
            # Positional arguments (paths, patterns). Must be safe characters only.
            if not _SAFE_TOKEN.fullmatch(token):
                raise InvalidTestCommand(
                    f"test command argument {token!r} contains unsafe characters"
                )
    return command
