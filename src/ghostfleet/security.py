"""Secret handling: keys come only from environment variables and are scrubbed from every message."""

from __future__ import annotations

import os

SECRET_ENV_VARS = (
    "NVIDIA_API_KEY",
    "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_API_TOKEN",
    "AMD_API_KEY",
    "SIMULAR_BOX_KEY",
    "INSTA_BOX_KEY",
)
REDACTED = "[redacted]"


def secret(name: str) -> str | None:
    if name not in SECRET_ENV_VARS:
        raise KeyError(f"{name} is not a registered secret variable")
    value = os.environ.get(name)
    return value or None


def redact(text: str) -> str:
    """Replace every configured secret value (at least 8 characters) in `text`."""
    for name in SECRET_ENV_VARS:
        value = os.environ.get(name)
        if value and len(value) >= 8:
            text = text.replace(value, REDACTED)
    return text
