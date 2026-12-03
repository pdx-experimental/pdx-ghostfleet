"""Property-based tests for routing policy.

The properties state what must hold for every Work Order, registry and ledger state,
not only the examples someone thought of.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from hypothesis import given, settings
from hypothesis import strategies as st

from ghostfleet.contracts import BudgetPolicy, DataClassification, PrivacyPolicy, RepoRef, RoutingPolicy, WorkOrder
from ghostfleet.providers import CostClass, Health, ProviderKind, ProviderRegistry, ProviderSpec
from ghostfleet.routing import Ledger, RouteStatus, StepRequest, route

CAPABILITIES = ["reasoning", "code_analysis", "shell", "git", "linux", "isolated_execution"]
SETTINGS = settings(max_examples=300, deadline=None)


@dataclass
class Scenario:
    order: WorkOrder
    request: StepRequest
    registry: ProviderRegistry
    grants: list[tuple[str, int]]
    prior_spend_micro: int
    paid_approved: bool

    def ledger(self) -> Ledger:
        ledger = Ledger()
        for index, (provider_id, amount) in enumerate(self.grants):
            ledger.grant(provider_id, "units", amount, f"grant-{index}")
        if self.prior_spend_micro:
            ledger.record_spend(self.order.work_order_id, "prior", self.prior_spend_micro, 10**12, "prior-spend")
        return ledger


@st.composite
def scenarios(draw) -> Scenario:
    count = draw(st.integers(min_value=1, max_value=8))
    specs: list[ProviderSpec] = []
    for index in range(count):
        cost = draw(st.sampled_from(list(CostClass)))
        quota_unit = "units" if cost in (CostClass.FREE_QUOTA, CostClass.FREE_CREDIT) and draw(st.booleans()) else None
        specs.append(
            ProviderSpec(
                provider_id=f"prov{index}.test",
                kind=draw(st.sampled_from(list(ProviderKind))),
                capabilities=frozenset(draw(st.sets(st.sampled_from(CAPABILITIES)))),
                cost_class=cost,
                quota_unit=quota_unit,
                leaves_machine=draw(st.booleans()),
                byok_local_only=draw(st.booleans()),
                health=draw(st.sampled_from(list(Health))),
                priority=draw(st.integers(min_value=0, max_value=1000)),
            )
        )
    ids = [s.provider_id for s in specs]
    free_only = draw(st.booleans())
    order = WorkOrder(
        work_order_id="wo-property-0001",
        objective="property test",
        repo=RepoRef(path="repo"),
        budget=BudgetPolicy(
            max_usd=0.0 if free_only else draw(st.floats(min_value=0.0, max_value=2.0, allow_nan=False)),
            free_only=free_only,
            paid_fallback_requires_approval=draw(st.booleans()),
        ),
        routing=RoutingPolicy(allow_provider_fallback=draw(st.booleans())),
        privacy=PrivacyPolicy(
            data_classification=draw(st.sampled_from(list(DataClassification))),
            allowed_destinations=tuple(draw(st.lists(st.sampled_from(ids), unique=True, max_size=len(ids)))),
        ),
    )
    request = StepRequest(
        kind=draw(st.sampled_from(list(ProviderKind))),
        required_capabilities=frozenset(draw(st.sets(st.sampled_from(CAPABILITIES), max_size=3))),
        estimated_units=draw(st.integers(min_value=1, max_value=50)),
        estimated_usd_micro=draw(st.integers(min_value=0, max_value=1_500_000)),
    )
    quota_ids = [s.provider_id for s in specs if s.quota_unit]
    grants = [(pid, draw(st.integers(min_value=1, max_value=100))) for pid in quota_ids if draw(st.booleans())]
    return Scenario(
        order=order,
        request=request,
        registry=ProviderRegistry(specs),
        grants=grants,
        prior_spend_micro=draw(st.integers(min_value=0, max_value=2_000_000)),
        paid_approved=draw(st.booleans()),
    )


def decide(s: Scenario):
    ledger = s.ledger()
    try:
        return route(s.order, s.request, s.registry, ledger, paid_approved=s.paid_approved), ledger_snapshot(s, ledger)
    finally:
        ledger.close()


def ledger_snapshot(s: Scenario, ledger: Ledger) -> dict[str, int | None]:
    return {spec.provider_id: ledger.remaining(spec.provider_id) for spec in s.registry}


@SETTINGS
@given(scenarios())
def test_every_ranked_provider_satisfies_every_constraint(s: Scenario):
    decision, remaining = decide(s)
    for provider_id in decision.ranked:
        spec = s.registry.get(provider_id)
        assert spec.kind is s.request.kind
        assert s.request.required_capabilities <= spec.capabilities
        assert spec.health is not Health.CIRCUIT_OPEN
        if spec.leaves_machine:
            assert s.order.privacy.data_classification.may_leave_machine
            assert provider_id in s.order.privacy.allowed_destinations
        if spec.byok_local_only:
            assert s.order.privacy.data_classification is DataClassification.PUBLIC
        if spec.cost_class is CostClass.PAID:
            assert not s.order.budget.free_only
            assert s.prior_spend_micro + s.request.estimated_usd_micro <= s.order.budget.max_usd_micro
        if spec.quota_unit:
            assert remaining[provider_id] is not None
            assert remaining[provider_id] >= s.request.estimated_units


@SETTINGS
@given(scenarios())
def test_sensitive_data_only_reaches_providers_that_stay_local(s: Scenario):
    decision, _ = decide(s)
    if not s.order.privacy.data_classification.may_leave_machine:
        assert all(not s.registry.get(pid).leaves_machine for pid in decision.ranked)


@SETTINGS
@given(scenarios())
def test_free_only_never_selects_or_proposes_paid(s: Scenario):
    decision, _ = decide(s)
    if s.order.budget.free_only:
        paid = {spec.provider_id for spec in s.registry if spec.cost_class is CostClass.PAID}
        assert paid.isdisjoint(decision.ranked)
        assert paid.isdisjoint(decision.approval_candidates)


@SETTINGS
@given(scenarios())
def test_paid_provider_requires_approval_when_the_order_says_so(s: Scenario):
    decision, _ = decide(s)
    if s.order.budget.paid_fallback_requires_approval and not s.paid_approved:
        assert all(s.registry.get(pid).cost_class is not CostClass.PAID for pid in decision.ranked)


@SETTINGS
@given(scenarios())
def test_decision_is_internally_consistent(s: Scenario):
    decision, _ = decide(s)
    assert set(decision.ranked).isdisjoint(decision.excluded)
    assert set(decision.excluded) <= {spec.provider_id for spec in s.registry}
    assert set(decision.approval_candidates).isdisjoint(decision.excluded)
    if decision.status is RouteStatus.SELECTED:
        assert decision.ranked and decision.selected == decision.ranked[0]
        assert decision.approval_candidates == ()
    elif decision.status is RouteStatus.NEEDS_APPROVAL:
        assert not decision.ranked and decision.selected is None and decision.approval_candidates
    else:
        assert not decision.ranked and decision.selected is None and not decision.approval_candidates
    if not s.order.routing.allow_provider_fallback:
        assert len(decision.ranked) <= 1


@SETTINGS
@given(scenarios(), st.randoms(use_true_random=False))
def test_decision_does_not_depend_on_registry_order_or_repeat_calls(s: Scenario, rng: random.Random):
    first, _ = decide(s)
    specs = list(s.registry)
    rng.shuffle(specs)
    shuffled = Scenario(**{**s.__dict__, "registry": ProviderRegistry(specs)})
    second, _ = decide(shuffled)
    third, _ = decide(s)
    assert first == second == third


@SETTINGS
@given(scenarios())
def test_free_candidates_are_always_ranked_before_paid(s: Scenario):
    decision, _ = decide(s)
    classes = [s.registry.get(pid).cost_class is CostClass.PAID for pid in decision.ranked]
    assert classes == sorted(classes)
