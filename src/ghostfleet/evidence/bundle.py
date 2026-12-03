"""Build the Kernel evidence bundle from the verifier's own measurements and ask the Kernel to judge it."""

from __future__ import annotations

from typing import Any

from prodocux_kernel.verification.evidence import verify_evidence_bundle

from ghostfleet.contracts.work_order import WorkOrder
from ghostfleet.evidence.rules import EVIDENCE_FIELDS, acceptance_rule_set, kernel_checks

MEASUREMENT_MEDIA_TYPE = "application/json"


def evidence_bundle(order: WorkOrder, measurements: dict[str, int], source_sha256: str,
                    request_id: str) -> dict[str, Any]:
    """`source_sha256` identifies the stored measurement document the values were read from."""
    missing = [name for name in EVIDENCE_FIELDS if name not in measurements]
    if missing:
        raise ValueError(f"measurements missing: {missing}")
    items = [
        {"evidence_id": name, "document_id": "verifier-rerun", "field_name": name, "value_type": "integer",
         "value": int(measurements[name]), "confidence": 1.0,
         "source_reference": {"schema_version": "prodocux_source_reference_v1", "source_sha256": source_sha256,
                              "media_type": MEASUREMENT_MEDIA_TYPE,
                              "locator": {"kind": "worksheet", "sheet": "measurements", "cell_range": f"B{i + 1}"},
                              "snippet": f"{name}={int(measurements[name])}", "truncated": False,
                              "extraction": {"method": "host_supplied", "extractor_id": "ghostfleet.verifier",
                                             "extractor_version": "1"}}}
        for i, name in enumerate(EVIDENCE_FIELDS)
    ]
    return {"schema_version": "prodocux_evidence_bundle_request_v1", "request_id": request_id,
            "rule_set": acceptance_rule_set(order),
            "documents": [{"document_id": "verifier-rerun", "source_sha256": source_sha256,
                           "media_type": MEASUREMENT_MEDIA_TYPE}],
            "evidence": items, "checks": kernel_checks(order)}


def kernel_verdict(order: WorkOrder, measurements: dict[str, int], source_sha256: str,
                   request_id: str) -> dict[str, Any]:
    """The published Kernel's verdict. Any exception propagates: no verdict means no success."""
    return verify_evidence_bundle(evidence_bundle(order, measurements, source_sha256, request_id))
