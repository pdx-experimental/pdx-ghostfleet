from __future__ import annotations

import pytest

from ghostfleet.routing import QuotaExceeded, SpendExceeded


def test_untracked_provider_has_no_balance(ledger):
    assert ledger.remaining("cloudflare.workers-ai") is None


def test_grant_and_consume(ledger):
    ledger.grant("cloudflare.workers-ai", "neurons", 1000, "g1")
    assert ledger.consume("cloudflare.workers-ai", "neurons", 400, "c1") == 600
    assert ledger.remaining("cloudflare.workers-ai") == 600


def test_consume_never_goes_negative(ledger):
    ledger.grant("simular.box", "credits", 100, "g1")
    with pytest.raises(QuotaExceeded):
        ledger.consume("simular.box", "credits", 101, "c1")
    assert ledger.remaining("simular.box") == 100


def test_consume_without_grant_fails(ledger):
    with pytest.raises(QuotaExceeded):
        ledger.consume("simular.box", "credits", 1, "c1")


def test_replayed_consume_does_not_double_charge(ledger):
    ledger.grant("simular.box", "credits", 100, "g1")
    ledger.consume("simular.box", "credits", 30, "c1")
    assert ledger.consume("simular.box", "credits", 30, "c1") == 70


def test_replayed_grant_does_not_double_credit(ledger):
    ledger.grant("simular.box", "credits", 100, "g1")
    ledger.grant("simular.box", "credits", 100, "g1")
    assert ledger.remaining("simular.box") == 100


def test_spend_is_capped_and_idempotent(ledger):
    assert ledger.record_spend("wo-1", "p", 600_000, 1_000_000, "s1") == 600_000
    assert ledger.record_spend("wo-1", "p", 600_000, 1_000_000, "s1") == 600_000
    with pytest.raises(SpendExceeded):
        ledger.record_spend("wo-1", "p", 500_000, 1_000_000, "s2")
    assert ledger.spent_micro("wo-1") == 600_000


def test_spend_is_per_work_order(ledger):
    ledger.record_spend("wo-1", "p", 900_000, 1_000_000, "s1")
    assert ledger.spent_micro("wo-2") == 0
