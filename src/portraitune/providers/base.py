"""Small common provider contract and safe failures."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from .http import ProviderError


class UnsupportedCapability(ProviderError):
    def __init__(self, provider: str, capability: str):
        self.provider = provider
        self.capability = capability
        super().__init__(provider, "unsupported_capability")
        self.args = (f"{provider} does not support {capability}",)


@dataclass(frozen=True)
class ProviderResult:
    provider: str
    requested_model: str
    served_model: str | None
    text: str | None = None
    image: bytes | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None
    provider_request_id: str | None = None


class Provider(Protocol):
    name: str

    def analyze(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        ...

    def edit(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        ...
