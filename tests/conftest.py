from __future__ import annotations

import pytest

from ghostfleet.contracts import PrivacyPolicy, RepoRef, WorkOrder
from ghostfleet.providers import default_registry
from ghostfleet.routing import Ledger

ALL_DESTINATIONS = (
    "nvidia.build",
    "cloudflare.workers-ai",
    "amd.token-lab",
    "simular.box",
    "instabox",
)


@pytest.fixture
def registry():
    return default_registry()


@pytest.fixture
def ledger():
    db = Ledger()
    yield db
    db.close()


@pytest.fixture
def order() -> WorkOrder:
    return WorkOrder(
        work_order_id="wo-test-0001",
        objective="Fix the failing tests",
        repo=RepoRef(path="examples/broken_repo"),
        privacy=PrivacyPolicy(allowed_destinations=ALL_DESTINATIONS),
    )
