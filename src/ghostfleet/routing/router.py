"""Deterministic routing policy.

Policy decides, always. A model may suggest a route elsewhere, but nothing here is overridable
by one: privacy, budget, quota, and approval rules are enforced by plain code.

`route` is a pure function of its inputs: same Work Order, request, registry and ledger state give
the same decision, regardless of registry iteration order.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from ghostfleet.contracts.work_order import DataClassification, WorkOrder
from ghostfleet.providers.registry import CostClass, Health, ProviderKind, ProviderRegistry, ProviderSpec
from ghostfleet.routing.ledger import LedgerView


class ExclusionReason(StrEnum):
    KIND_MISMATCH = "kind_mismatch"
    MISSING_CAPABILITY = "missing_capability"
    CIRCUIT_OPEN = "circuit_open"
    DATA_CLASSIFICATION = "data_classification_may_not_leave_machine"
    DESTINATION_NOT_ALLOWED = "destination_not_allowed"
    PROVIDER_TERMS = "provider_terms_require_public_data"
    PAID_NOT_ALLOWED = "paid_provider_not_allowed_free_only"
    BUDGET_EXHAUSTED = "usd_budget_exhausted"
    QUOTA_UNTRACKED = "quota_untracked"
    QUOTA_EXHAUSTED = "quota_exhausted"


class RouteStatus(StrEnum):
    SELECTED = "selected"
    NEEDS_APPROVAL = "needs_approval"  # only paid options remain and the Work Order requires approval
    NO_ROUTE = "no_route"


class StepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ProviderKind
    required_capabilities: frozenset[str] = frozenset()
    estimated_units: int = Field(default=1, ge=1)  # in the provider's quota unit
    estimated_usd_micro: int = Field(default=0, ge=0)  # charged only if a paid provider is used


class RouteDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: RouteStatus
    selected: str | None
    ranked: tuple[str, ...]  # selected first, then fallbacks in order
    excluded: dict[str, ExclusionReason]
    approval_candidates: tuple[str, ...] = ()


def _exclusion(
    spec: ProviderSpec, order: WorkOrder, request: StepRequest, ledger: LedgerView
) -> ExclusionReason | None:
    """First failing rule for a provider, in a fixed order, or None if it is eligible."""
    if spec.kind is not request.kind:
        return ExclusionReason.KIND_MISMATCH
    if not request.required_capabilities <= spec.capabilities:
        return ExclusionReason.MISSING_CAPABILITY
    if spec.health is Health.CIRCUIT_OPEN:
        return ExclusionReason.CIRCUIT_OPEN
    privacy = order.privacy
    if spec.leaves_machine:
        if not privacy.data_classification.may_leave_machine:
            return ExclusionReason.DATA_CLASSIFICATION
        if spec.provider_id not in privacy.allowed_destinations:
            return ExclusionReason.DESTINATION_NOT_ALLOWED
    if spec.byok_local_only and privacy.data_classification is not DataClassification.PUBLIC:
        return ExclusionReason.PROVIDER_TERMS
    if spec.cost_class is CostClass.PAID:
        if order.budget.free_only:
            return ExclusionReason.PAID_NOT_ALLOWED
        if ledger.spent_micro(order.work_order_id) + request.estimated_usd_micro > order.budget.max_usd_micro:
            return ExclusionReason.BUDGET_EXHAUSTED
    if spec.quota_unit is not None:
        remaining = ledger.remaining(spec.provider_id)
        if remaining is None:
            return ExclusionReason.QUOTA_UNTRACKED
        if remaining < request.estimated_units:
            return ExclusionReason.QUOTA_EXHAUSTED
    return None


def _rank_key(spec: ProviderSpec) -> tuple[int, int, int, str]:
    return (1 if spec.health is Health.DEGRADED else 0, int(spec.cost_class), spec.priority, spec.provider_id)


def route(
    order: WorkOrder,
    request: StepRequest,
    registry: ProviderRegistry,
    ledger: LedgerView,
    *,
    paid_approved: bool = False,
) -> RouteDecision:
    excluded: dict[str, ExclusionReason] = {}
    free: list[ProviderSpec] = []
    paid: list[ProviderSpec] = []
    for spec in registry:
        reason = _exclusion(spec, order, request, ledger)
        if reason is not None:
            excluded[spec.provider_id] = reason
        elif spec.cost_class is CostClass.PAID:
            paid.append(spec)
        else:
            free.append(spec)

    free.sort(key=_rank_key)
    paid.sort(key=_rank_key)
    paid_usable = bool(paid) and (paid_approved or not order.budget.paid_fallback_requires_approval)
    candidates = free + (paid if paid_usable else [])

    if not order.routing.allow_provider_fallback:
        candidates = candidates[:1]

    ranked = tuple(spec.provider_id for spec in candidates)
    if ranked:
        return RouteDecision(status=RouteStatus.SELECTED, selected=ranked[0], ranked=ranked, excluded=excluded)
    if paid:
        return RouteDecision(
            status=RouteStatus.NEEDS_APPROVAL,
            selected=None,
            ranked=(),
            excluded=excluded,
            approval_candidates=tuple(spec.provider_id for spec in paid),
        )
    return RouteDecision(status=RouteStatus.NO_ROUTE, selected=None, ranked=(), excluded=excluded)
