"""Direct, explicit multimodal provider adapters."""

from .base import ProviderResult, UnsupportedCapability
from .capabilities import capabilities_for, providers

__all__ = ["ProviderResult", "UnsupportedCapability", "capabilities_for", "providers"]
