"""Work Order contract: what to do, what it may cost, where data may go, and how success is judged."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,127}$")]
RelativePath = Annotated[str, Field(min_length=1, max_length=256)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DataClassification(StrEnum):
    """Only PUBLIC and NON_SENSITIVE content may leave the local machine."""

    PUBLIC = "public"
    NON_SENSITIVE = "non_sensitive"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"

    @property
    def may_leave_machine(self) -> bool:
        return self in {DataClassification.PUBLIC, DataClassification.NON_SENSITIVE}


class RepoRef(Strict):
    """A repository the work applies to. `path` is a local checkout; GhostFleet never trusts a remote's report of it."""

    path: str = Field(min_length=1, max_length=512)
    ref: str = Field(default="HEAD", min_length=1, max_length=128)


class BudgetPolicy(Strict):
    """USD spend only. Free quotas are tracked separately and are never converted into dollars."""

    max_usd: float = Field(default=0.0, ge=0, le=1000)
    free_only: bool = True
    paid_fallback_requires_approval: bool = True

    @model_validator(mode="after")
    def free_only_means_no_spend(self) -> BudgetPolicy:
        if self.free_only and self.max_usd > 0:
            raise ValueError("free_only is incompatible with a positive max_usd")
        return self

    @property
    def max_usd_micro(self) -> int:
        return round(self.max_usd * 1_000_000)


class RoutingPolicy(Strict):
    required_capabilities: tuple[str, ...] = ()
    max_latency_seconds: int = Field(default=90, ge=1, le=3600)
    allow_provider_fallback: bool = True


class PrivacyPolicy(Strict):
    data_classification: DataClassification = DataClassification.NON_SENSITIVE
    allowed_destinations: tuple[Identifier, ...] = ()


class AcceptancePolicy(Strict):
    """Inputs to the deterministic verifier. Models and workers never decide success."""

    min_total_tests: int = Field(default=1, ge=1)
    max_diff_lines: int = Field(default=200, ge=1, le=100_000)
    protected_paths: tuple[RelativePath, ...] = ()

    @field_validator("protected_paths")
    @classmethod
    def reject_escaping_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            normalized = item.replace("\\", "/")
            if normalized.startswith("/") or ".." in normalized.split("/") or ":" in normalized.split("/")[0]:
                raise ValueError(f"protected path must be relative and stay inside the repo: {item!r}")
        return value


class WorkOrder(Strict):
    work_order_id: Identifier
    objective: str = Field(min_length=1, max_length=2000)
    repo: RepoRef
    budget: BudgetPolicy = BudgetPolicy()
    routing: RoutingPolicy = RoutingPolicy()
    privacy: PrivacyPolicy = PrivacyPolicy()
    acceptance: AcceptancePolicy = AcceptancePolicy()
    max_runtime_minutes: int = Field(default=30, ge=1, le=240)
