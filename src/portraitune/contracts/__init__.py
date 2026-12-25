"""Versioned contracts owned by the core repository."""

from .evaluation import EVALUATION_CONTRACTS
from .optimization import OPTIMIZATION_CONTRACTS
from .v1 import CONTRACTS as _BASE_CONTRACTS

CONTRACTS = {**_BASE_CONTRACTS, **OPTIMIZATION_CONTRACTS, **EVALUATION_CONTRACTS}

__all__ = ["CONTRACTS"]
