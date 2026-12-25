"""Runtime configuration and private data-root validation."""

import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError, field_validator


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_dir: Path
    allow_paid_inference: bool = False
    max_spend_usd: Decimal = Decimal("0")
    request_cost_reserve_usd: Decimal = Decimal("0")
    max_inferences: int = 1
    max_generations: int = 1
    max_concurrency: int = 1
    timeout_seconds: float = 120
    max_retries: int = 2
    retention_days: int = 90
    identity_threshold: float = 0.363
    evaluation_confidence_threshold: float = 0.8
    openai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    input_usd_per_million_tokens: Decimal | None = None
    output_usd_per_million_tokens: Decimal | None = None

    @field_validator("max_spend_usd", "request_cost_reserve_usd")
    @classmethod
    def nonnegative_cost(cls, value: Decimal) -> Decimal:
        if value < 0:
            raise ValueError("cost limits must be nonnegative")
        return value

    @field_validator("input_usd_per_million_tokens", "output_usd_per_million_tokens")
    @classmethod
    def nonnegative_rate(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value < 0:
            raise ValueError("token rates must be nonnegative")
        return value

    @field_validator("identity_threshold")
    @classmethod
    def valid_identity_threshold(cls, value: float) -> float:
        if not 0 <= value <= 1:
            raise ValueError("identity threshold must be between zero and one")
        return value

    @field_validator("evaluation_confidence_threshold")
    @classmethod
    def valid_evaluation_threshold(cls, value: float) -> float:
        if not 0 <= value <= 1:
            raise ValueError("evaluation confidence threshold must be between zero and one")
        return value


def _decimal_env(name: str) -> Decimal | None:
    value = os.getenv(name)
    if value is None or value == "":
        return None
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a decimal value") from exc


def default_data_dir() -> Path:
    if os.name == "nt":
        local = os.getenv("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData/Local"
        return base / "Portraitune"
    return Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "portraitune"


def load_settings() -> Settings:
    raw = {
        "data_dir": Path(os.getenv("PORTRAITUNE_DATA_DIR") or default_data_dir()),
        "allow_paid_inference": os.getenv("PORTRAITUNE_ALLOW_PAID_INFERENCE") == "1",
        "max_spend_usd": _decimal_env("PORTRAITUNE_MAX_SPEND_USD") or Decimal("0"),
        "request_cost_reserve_usd": _decimal_env("PORTRAITUNE_REQUEST_COST_RESERVE_USD") or Decimal("0"),
        "max_inferences": int(os.getenv("PORTRAITUNE_MAX_INFERENCES", "1")),
        "max_generations": int(os.getenv("PORTRAITUNE_MAX_GENERATIONS", "1")),
        "max_concurrency": int(os.getenv("PORTRAITUNE_MAX_CONCURRENCY", "1")),
        "timeout_seconds": float(os.getenv("PORTRAITUNE_TIMEOUT_SECONDS", "120")),
        "max_retries": int(os.getenv("PORTRAITUNE_MAX_RETRIES", "2")),
        "retention_days": int(os.getenv("PORTRAITUNE_RETENTION_DAYS", "90")),
        "identity_threshold": float(os.getenv("PORTRAITUNE_IDENTITY_THRESHOLD", "0.363")),
        "evaluation_confidence_threshold": float(
            os.getenv("PORTRAITUNE_EVALUATION_CONFIDENCE_THRESHOLD", "0.8")
        ),
        "openai_api_key": os.getenv("OPENAI_API_KEY") or None,
        "gemini_api_key": os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or None,
        "input_usd_per_million_tokens": _decimal_env("PORTRAITUNE_INPUT_USD_PER_MILLION_TOKENS"),
        "output_usd_per_million_tokens": _decimal_env("PORTRAITUNE_OUTPUT_USD_PER_MILLION_TOKENS"),
    }
    try:
        settings = Settings.model_validate(raw)
    except ValidationError as exc:
        raise ValueError("invalid Portraitune runtime configuration") from exc
    validate_settings(settings)
    return settings


def validate_settings(settings: Settings) -> None:
    if not 1 <= settings.max_concurrency <= 8:
        raise ValueError("PORTRAITUNE_MAX_CONCURRENCY must be between 1 and 8")
    if not 1 <= settings.max_inferences <= 20 or not 1 <= settings.max_generations <= 20:
        raise ValueError("per-run inference and generation limits must be between 1 and 20")
    if not 0 <= settings.max_retries <= 2:
        raise ValueError("PORTRAITUNE_MAX_RETRIES must be between 0 and 2")
    if not 1 <= settings.timeout_seconds <= 300:
        raise ValueError("PORTRAITUNE_TIMEOUT_SECONDS must be between 1 and 300")
    if not 1 <= settings.retention_days <= 3650:
        raise ValueError("PORTRAITUNE_RETENTION_DAYS must be between 1 and 3650")
    if settings.allow_paid_inference and (
        settings.max_spend_usd <= 0 or settings.request_cost_reserve_usd <= 0
    ):
        raise ValueError("paid inference requires positive run and per-request cost limits")
    if settings.request_cost_reserve_usd > settings.max_spend_usd:
        raise ValueError("per-request cost reserve cannot exceed the configured run limit")


def ensure_private_root(settings: Settings) -> Path:
    root = settings.data_dir.expanduser().resolve()
    if _inside_git_checkout(root):
        raise ValueError("private data directory must be outside every Git checkout")
    for name in ("originals", "artifacts", "tmp"):
        directory = root / name
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("private data subdirectories cannot be symlinks")
        try:
            directory.resolve().relative_to(root)
        except ValueError as exc:
            raise ValueError("private data subdirectories must stay inside the data root") from exc
        if os.name != "nt":
            root.chmod(0o700)
            directory.chmod(0o700)
    probe = root / ".write-check"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise ValueError("private data directory is not writable") from exc
    return root


def _inside_git_checkout(path: Path) -> bool:
    for parent in (path, *path.parents):
        marker = parent / ".git"
        if marker.is_dir() or marker.is_file():
            return True
    return False
