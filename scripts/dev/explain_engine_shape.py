"""Explain why a governance document fails the Engine's shape check (developer aid).

Usage: python scripts/dev/explain_engine_shape.py authorization_register
"""
from __future__ import annotations

import sys

from jsonschema import Draft202012Validator, FormatChecker
from pdx_artifact_engine.contracts.external_operations import validation as v

from ghostfleet.engine import governance as gov

SAMPLES = {
    "authorization_register": lambda: gov.authorization_register(
        "wo-int-0001", "mock.computer", "a" * 64, "operator@local", gov.Principals(),
        "2026-11-24T00:00:00+00:00", "2026-11-24T01:00:00+00:00"),
    "issuer_freshness": lambda: gov.issuer_freshness(gov.Principals(), 1_800_000_000),
}


def main(kind: str) -> int:
    doc = SAMPLES[kind]()
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema",
              "$ref": "urn:pdx:draft:er003:support:2#/$defs/" + kind}
    errors = list(Draft202012Validator(schema, registry=v.REGISTRY, format_checker=FormatChecker()).iter_errors(doc))
    for err in errors:
        print("/".join(map(str, err.absolute_path)) or "$", "->", err.message[:300])
    print("valid" if not errors else f"{len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
