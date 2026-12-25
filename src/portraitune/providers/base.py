"""Small common provider contract and safe failures."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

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


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _nonnegative_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def result_from_response(
    provider: str,
    requested: str,
    response: dict[str, Any],
    request_id: str | None,
    *,
    text: str | None = None,
    image: bytes | None = None,
) -> ProviderResult:
    usage = response.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    value = usage.get("cost_usd", response.get("cost_usd"))
    cost = None
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            amount = None
        if amount is not None and amount.is_finite() and amount >= 0:
            cost = amount
    return ProviderResult(
        provider=provider,
        requested_model=requested,
        served_model=_optional_string(response.get("model")),
        text=text,
        image=image,
        input_tokens=_nonnegative_int(usage.get("input_tokens")),
        output_tokens=_nonnegative_int(usage.get("output_tokens")),
        cost_usd=cost,
        provider_request_id=_optional_string(response.get("id") or request_id),
    )


class Provider(Protocol):
    name: str

    def analyze(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        ...

    def edit(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        ...
