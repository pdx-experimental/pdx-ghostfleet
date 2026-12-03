"""Provider capability registry. Adding a provider means one adapter file plus one entry here."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from enum import IntEnum, StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

ProviderId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9.-]{2,127}$")]


class ProviderKind(StrEnum):
    MODEL = "model"
    COMPUTER = "computer"


class CostClass(IntEnum):
    """Lower value is preferred. Local and mock cost nothing and never leave the machine."""

    LOCAL = 0
    FREE_RATE_LIMITED = 1  # no quota ledger; limited by the provider's rate limits
    FREE_QUOTA = 2  # recurring allowance tracked in the quota ledger
    FREE_CREDIT = 3  # one-time credits tracked in the quota ledger
    PAID = 4  # spends USD

    @property
    def is_free(self) -> bool:
        return self is not CostClass.PAID


class Health(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    CIRCUIT_OPEN = "circuit_open"  # recent failures; excluded until it recovers


class ProviderSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_id: ProviderId
    kind: ProviderKind
    capabilities: frozenset[str]
    cost_class: CostClass
    quota_unit: str | None = None
    leaves_machine: bool = True
    sandboxed: bool = False
    byok_local_only: bool = False
    health: Health = Health.OK
    priority: int = 100

    def with_health(self, health: Health) -> ProviderSpec:
        return self.model_copy(update={"health": health})


class ProviderRegistry:
    """Immutable-by-convention collection of provider specs."""

    def __init__(self, specs: Iterable[ProviderSpec]) -> None:
        by_id: dict[str, ProviderSpec] = {}
        for spec in specs:
            if spec.provider_id in by_id:
                raise ValueError(f"duplicate provider id: {spec.provider_id}")
            by_id[spec.provider_id] = spec
        self._by_id = by_id

    def __iter__(self) -> Iterator[ProviderSpec]:
        return iter(sorted(self._by_id.values(), key=lambda s: s.provider_id))

    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, provider_id: str) -> ProviderSpec:
        return self._by_id[provider_id]

    def __contains__(self, provider_id: object) -> bool:
        return provider_id in self._by_id


_MODEL_CODE = frozenset({"reasoning", "code_analysis", "text_generation", "code_review"})


def default_registry() -> ProviderRegistry:
    """Real providers. Facts here were checked against live accounts on 2026-11-24.

    Mocks are not included: they cost nothing and would always win routing. Use `mock_registry()` for offline runs.
    """
    return ProviderRegistry(
        [
            ProviderSpec(
                provider_id="nvidia.build",
                kind=ProviderKind.MODEL,
                capabilities=_MODEL_CODE | {"summarization"},
                cost_class=CostClass.FREE_RATE_LIMITED,
                priority=10,
            ),
            ProviderSpec(
                provider_id="cloudflare.workers-ai",
                kind=ProviderKind.MODEL,
                capabilities=_MODEL_CODE | {"classification", "summarization"},
                cost_class=CostClass.FREE_QUOTA,
                quota_unit="neurons",
                priority=20,
            ),
            ProviderSpec(
                provider_id="amd.token-lab",
                kind=ProviderKind.MODEL,
                capabilities=_MODEL_CODE,
                cost_class=CostClass.FREE_RATE_LIMITED,
                byok_local_only=True,
                priority=30,
            ),
            ProviderSpec(
                provider_id="local.worker",
                kind=ProviderKind.COMPUTER,
                capabilities=frozenset({"shell", "git", "python"}),
                cost_class=CostClass.LOCAL,
                leaves_machine=False,
                sandboxed=False,
                priority=50,
            ),
            ProviderSpec(
                provider_id="simular.box",
                kind=ProviderKind.COMPUTER,
                capabilities=frozenset({"linux", "shell", "git", "python", "isolated_execution"}),
                cost_class=CostClass.FREE_CREDIT,
                quota_unit="credits",
                sandboxed=True,
                priority=10,
            ),
            ProviderSpec(
                provider_id="instabox",
                kind=ProviderKind.COMPUTER,
                capabilities=frozenset({"linux", "shell", "git", "python", "isolated_execution"}),
                cost_class=CostClass.FREE_RATE_LIMITED,
                sandboxed=True,
                priority=20,
            ),
        ]
    )


def mock_registry() -> ProviderRegistry:
    """Offline providers for tests and the keyless demo."""
    return ProviderRegistry(
        [
            ProviderSpec(
                provider_id="mock.model",
                kind=ProviderKind.MODEL,
                capabilities=_MODEL_CODE | {"classification", "summarization"},
                cost_class=CostClass.LOCAL,
                leaves_machine=False,
                priority=900,
            ),
            ProviderSpec(
                provider_id="mock.computer",
                kind=ProviderKind.COMPUTER,
                capabilities=frozenset({"linux", "shell", "git", "python", "isolated_execution"}),
                cost_class=CostClass.LOCAL,
                leaves_machine=False,
                sandboxed=True,
                priority=900,
            ),
        ]
    )
