"""Model-based property tests for the quota and spend ledger.

A trivial in-memory model is the reference. Any sequence of operations, including replays
of the same idempotency key, must leave the real ledger and the model in agreement.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ghostfleet.routing import Ledger, QuotaExceeded, SpendExceeded

SETTINGS = settings(max_examples=300, deadline=None)
PROVIDERS = ["cloudflare.workers-ai", "simular.box"]

quota_ops = st.lists(
    st.one_of(
        st.tuples(st.just("grant"), st.sampled_from(PROVIDERS), st.integers(1, 500), st.integers(0, 12)),
        st.tuples(st.just("consume"), st.sampled_from(PROVIDERS), st.integers(1, 500), st.integers(0, 12)),
    ),
    max_size=40,
)


@SETTINGS
@given(quota_ops)
def test_quota_matches_model_and_never_goes_negative(ops):
    ledger = Ledger()
    try:
        balances: dict[str, int] = {}
        seen: set[str] = set()
        for kind, provider, amount, key_id in ops:
            key = f"{kind}-{key_id}"
            if kind == "grant":
                ledger.grant(provider, "units", amount, key)
                if key not in seen:
                    balances[provider] = balances.get(provider, 0) + amount
                seen.add(key)
            else:
                try:
                    ledger.consume(provider, "units", amount, key)
                    if key not in seen:
                        balances[provider] -= amount
                    seen.add(key)
                except QuotaExceeded:
                    assert key not in seen
                    assert balances.get(provider, 0) < amount
            for name in PROVIDERS:
                actual = ledger.remaining(name)
                assert actual == balances.get(name)
                assert actual is None or actual >= 0
    finally:
        ledger.close()


spend_ops = st.lists(
    st.tuples(st.sampled_from(["wo-a", "wo-b"]), st.integers(1, 400_000), st.integers(0, 10)),
    max_size=40,
)


@SETTINGS
@given(spend_ops, st.integers(min_value=1, max_value=1_000_000))
def test_spend_never_exceeds_the_cap_and_replays_do_not_double_charge(ops, cap):
    ledger = Ledger()
    try:
        totals = {"wo-a": 0, "wo-b": 0}
        charged: dict[str, tuple[str, int]] = {}
        for work_order, amount, key_id in ops:
            key = f"spend-{key_id}"
            try:
                ledger.record_spend(work_order, "p", amount, cap, key)
                if key not in charged:
                    totals[work_order] += amount
                    charged[key] = (work_order, amount)
            except SpendExceeded:
                assert key not in charged
                assert totals[work_order] + amount > cap
            for name, expected in totals.items():
                assert ledger.spent_micro(name) == expected
                assert expected <= cap
    finally:
        ledger.close()
