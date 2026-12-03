"""Assemble providers from the environment. A provider is offered only if its keys are present."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghostfleet.demo import DEMO_REPO, mock_fix_answer
from ghostfleet.providers import ProviderRegistry, default_registry, mock_registry
from ghostfleet.providers.base import ComputerProvider
from ghostfleet.providers.computers import MockComputer
from ghostfleet.providers.computers.instabox import InstaBoxComputer
from ghostfleet.providers.computers.simular_box import SimularBoxComputer
from ghostfleet.providers.models import CloudflareWorkersAI, MockModel, NvidiaBuild
from ghostfleet.security import secret


@dataclass
class Providers:
    registry: ProviderRegistry
    models: dict[str, Any]
    computers: dict[str, ComputerProvider]
    offline: bool

    def describe(self) -> list[str]:
        return [f"{spec.provider_id} ({spec.kind.value}, {spec.cost_class.name.lower()})" for spec in self.registry]


def offline_providers(work_dir: Path) -> Providers:
    return Providers(registry=mock_registry(), models={"mock.model": MockModel(mock_fix_answer())},
                     computers={"mock.computer": MockComputer(work_dir / "mock-computer.sqlite3")}, offline=True)


def live_providers(repo_parent: Path = DEMO_REPO.parent) -> Providers:
    models: dict[str, Any] = {}
    computers: dict[str, ComputerProvider] = {}
    if secret("NVIDIA_API_KEY"):
        models["nvidia.build"] = NvidiaBuild()
    if secret("CLOUDFLARE_ACCOUNT_ID") and secret("CLOUDFLARE_API_TOKEN"):
        models["cloudflare.workers-ai"] = CloudflareWorkersAI()
    if secret("SIMULAR_BOX_KEY"):
        computers["simular.box"] = SimularBoxComputer(repo_parent)
    if secret("INSTA_BOX_KEY"):
        computers["instabox"] = InstaBoxComputer(repo_parent)
    available = set(models) | set(computers)
    registry = ProviderRegistry(spec for spec in default_registry() if spec.provider_id in available)
    return Providers(registry=registry, models=models, computers=computers, offline=False)
