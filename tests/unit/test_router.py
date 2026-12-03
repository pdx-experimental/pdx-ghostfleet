from __future__ import annotations

from ghostfleet.contracts import BudgetPolicy, DataClassification, PrivacyPolicy, RoutingPolicy
from ghostfleet.providers import (
    CostClass,
    Health,
    ProviderKind,
    ProviderRegistry,
    ProviderSpec,
    default_registry,
    mock_registry,
)
from ghostfleet.routing import ExclusionReason, RouteStatus, StepRequest, route

REASONING = StepRequest(kind=ProviderKind.MODEL, required_capabilities=frozenset({"reasoning"}))
ISOLATED = StepRequest(kind=ProviderKind.COMPUTER, required_capabilities=frozenset({"isolated_execution", "git"}))


def with_changes(order, **sections):
    return order.model_copy(update=sections)


def test_prefers_rate_limited_free_model_then_quota_model(order, registry, ledger):
    ledger.grant("cloudflare.workers-ai", "neurons", 10_000, "g1")
    decision = route(order, REASONING, registry, ledger)
    assert decision.status is RouteStatus.SELECTED
    assert decision.selected == "nvidia.build"
    assert decision.ranked == ("nvidia.build", "cloudflare.workers-ai")


def test_amd_excluded_unless_data_is_public(order, registry, ledger):
    ledger.grant("cloudflare.workers-ai", "neurons", 10_000, "g1")
    decision = route(order, REASONING, registry, ledger)
    assert decision.excluded["amd.token-lab"] is ExclusionReason.PROVIDER_TERMS

    public = with_changes(
        order,
        privacy=PrivacyPolicy(
            data_classification=DataClassification.PUBLIC, allowed_destinations=order.privacy.allowed_destinations
        ),
    )
    assert "amd.token-lab" in route(public, REASONING, registry, ledger).ranked


def test_sensitive_data_never_leaves_the_machine(order, registry, ledger):
    sensitive = with_changes(
        order,
        privacy=PrivacyPolicy(
            data_classification=DataClassification.SENSITIVE, allowed_destinations=order.privacy.allowed_destinations
        ),
    )
    decision = route(sensitive, REASONING, registry, ledger)
    assert decision.status is RouteStatus.NO_ROUTE
    assert decision.excluded["nvidia.build"] is ExclusionReason.DATA_CLASSIFICATION

    offline = route(sensitive, REASONING, mock_registry(), ledger)
    assert offline.selected == "mock.model"


def test_destination_must_be_allowed(order, registry, ledger):
    narrowed = with_changes(order, privacy=PrivacyPolicy(allowed_destinations=("cloudflare.workers-ai",)))
    ledger.grant("cloudflare.workers-ai", "neurons", 10_000, "g1")
    decision = route(narrowed, REASONING, registry, ledger)
    assert decision.ranked == ("cloudflare.workers-ai",)
    assert decision.excluded["nvidia.build"] is ExclusionReason.DESTINATION_NOT_ALLOWED


def test_quota_untracked_and_exhausted(order, registry, ledger):
    untracked = route(order, REASONING, registry, ledger)
    assert untracked.excluded["cloudflare.workers-ai"] is ExclusionReason.QUOTA_UNTRACKED
    ledger.grant("cloudflare.workers-ai", "neurons", 10, "g1")
    big = REASONING.model_copy(update={"estimated_units": 100})
    assert route(order, big, registry, ledger).excluded["cloudflare.workers-ai"] is ExclusionReason.QUOTA_EXHAUSTED


def test_local_worker_is_not_isolated(order, registry, ledger):
    ledger.grant("simular.box", "credits", 5000, "g1")
    decision = route(order, ISOLATED, registry, ledger)
    assert decision.excluded["local.worker"] is ExclusionReason.MISSING_CAPABILITY
    assert decision.selected == "instabox"  # free rate-limited ranks before one-time credits


def test_circuit_open_excluded_and_degraded_ranked_last(order, ledger):
    base = default_registry()
    registry = ProviderRegistry(
        [
            base.get("nvidia.build").with_health(Health.DEGRADED),
            base.get("cloudflare.workers-ai").with_health(Health.OK),
            base.get("amd.token-lab").with_health(Health.CIRCUIT_OPEN),
        ]
    )
    ledger.grant("cloudflare.workers-ai", "neurons", 10_000, "g1")
    decision = route(order, REASONING, registry, ledger)
    assert decision.ranked == ("cloudflare.workers-ai", "nvidia.build")
    assert decision.excluded["amd.token-lab"] is ExclusionReason.CIRCUIT_OPEN


def test_no_fallback_keeps_only_the_best(order, registry, ledger):
    ledger.grant("cloudflare.workers-ai", "neurons", 10_000, "g1")
    single = with_changes(order, routing=RoutingPolicy(allow_provider_fallback=False))
    assert route(single, REASONING, registry, ledger).ranked == ("nvidia.build",)


def _paid_registry() -> ProviderRegistry:
    paid = ProviderSpec(
        provider_id="paid.model",
        kind=ProviderKind.MODEL,
        capabilities=frozenset({"reasoning"}),
        cost_class=CostClass.PAID,
    )
    return ProviderRegistry([paid])


def test_free_only_excludes_paid(order, ledger):
    paid_order = with_changes(order, privacy=PrivacyPolicy(allowed_destinations=("paid.model",)))
    decision = route(paid_order, REASONING, _paid_registry(), ledger)
    assert decision.excluded["paid.model"] is ExclusionReason.PAID_NOT_ALLOWED
    assert decision.status is RouteStatus.NO_ROUTE


def test_paid_needs_approval_then_respects_budget(order, ledger):
    paid_order = with_changes(
        order,
        privacy=PrivacyPolicy(allowed_destinations=("paid.model",)),
        budget=BudgetPolicy(max_usd=1.0, free_only=False),
    )
    request = REASONING.model_copy(update={"estimated_usd_micro": 300_000})
    pending = route(paid_order, request, _paid_registry(), ledger)
    assert pending.status is RouteStatus.NEEDS_APPROVAL
    assert pending.approval_candidates == ("paid.model",)

    approved = route(paid_order, request, _paid_registry(), ledger, paid_approved=True)
    assert approved.selected == "paid.model"

    ledger.record_spend(paid_order.work_order_id, "paid.model", 800_000, paid_order.budget.max_usd_micro, "s1")
    exhausted = route(paid_order, request, _paid_registry(), ledger, paid_approved=True)
    assert exhausted.excluded["paid.model"] is ExclusionReason.BUDGET_EXHAUSTED


def test_routing_is_independent_of_registry_order(order, registry, ledger):
    ledger.grant("cloudflare.workers-ai", "neurons", 10_000, "g1")
    specs = list(registry)
    forward = route(order, REASONING, ProviderRegistry(specs), ledger)
    backward = route(order, REASONING, ProviderRegistry(reversed(specs)), ledger)
    assert forward == backward
