"""Provider capability ledger; live status is never inferred from fixtures."""

from ..config import Settings
from ..contracts.v1 import CapabilityStatus, ProviderCapabilityContract
from .base import Provider
from .gemini import GeminiProvider
from .openai import OpenAIProvider

_OPENAI_VISION = "https://developers.openai.com/api/docs/guides/images-vision.md"
_OPENAI_EDIT = "https://developers.openai.com/api/docs/guides/image-generation.md"
_GEMINI_VISION = "https://ai.google.dev/gemini-api/docs/image-understanding"
_GEMINI_EDIT = "https://ai.google.dev/gemini-api/docs/image-generation"


_CAPABILITY_ROWS = {
    "openai": [
        ("image_analysis", CapabilityStatus.DOCUMENTED, _OPENAI_VISION),
        ("analysis_request_shape", CapabilityStatus.FIXTURE_VERIFIED, _OPENAI_VISION),
        ("image_editing", CapabilityStatus.DOCUMENTED, _OPENAI_EDIT),
        ("edit_request_shape", CapabilityStatus.FIXTURE_VERIFIED, _OPENAI_EDIT),
        ("live_analysis", CapabilityStatus.UNVERIFIED, None),
        ("live_editing", CapabilityStatus.UNVERIFIED, None),
        ("batching", CapabilityStatus.UNSUPPORTED, None),
        ("seed_control", CapabilityStatus.UNSUPPORTED, None),
        ("served_model_metadata", CapabilityStatus.UNVERIFIED, None),
    ],
    "gemini": [
        ("image_analysis", CapabilityStatus.DOCUMENTED, _GEMINI_VISION),
        ("analysis_request_shape", CapabilityStatus.FIXTURE_VERIFIED, _GEMINI_VISION),
        ("image_editing", CapabilityStatus.DOCUMENTED, _GEMINI_EDIT),
        ("edit_request_shape", CapabilityStatus.FIXTURE_VERIFIED, _GEMINI_EDIT),
        ("live_analysis", CapabilityStatus.UNVERIFIED, None),
        ("live_editing", CapabilityStatus.UNVERIFIED, None),
        ("batching", CapabilityStatus.UNSUPPORTED, None),
        ("seed_control", CapabilityStatus.UNSUPPORTED, None),
        ("served_model_metadata", CapabilityStatus.UNVERIFIED, None),
    ],
}


def capabilities_for(provider: str) -> list[ProviderCapabilityContract]:
    if provider not in _CAPABILITY_ROWS:
        raise ValueError(f"unknown provider: {provider}")
    return [
        ProviderCapabilityContract(
            provider=provider,
            capability=name,
            status=status,
            evidence_url=url,
        )
        for name, status, url in _CAPABILITY_ROWS[provider]
    ]


def providers(
    settings: Settings, transport=None
) -> dict[str, Provider]:
    return {
        "openai": OpenAIProvider(settings, transport=transport),
        "gemini": GeminiProvider(settings, transport=transport),
    }
