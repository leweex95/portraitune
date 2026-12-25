"""OpenAI Responses vision and Images editing routes."""

import base64
from typing import Any

import httpx

from ..config import Settings
from ..images import ImageValidationError, inspect_image
from .base import ProviderResult, UnsupportedCapability
from .http import MalformedResponse, ProviderError, post


class OpenAIProvider:
    name = "openai"
    _base = "https://api.openai.com/v1"

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def analyze(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        _require_key(self.settings)
        _one_image(image, media_type)
        data_url = f"data:{media_type};base64,{base64.b64encode(image).decode('ascii')}"
        body = {
            "model": model,
            "input": [{
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_image", "image_url": data_url, "detail": "auto"},
                ],
            }],
        }
        response, raw = self._send("/responses", body)
        text = _response_text(response)
        return _result(self.name, model, response, text=text, request=raw)

    def edit(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        _require_key(self.settings)
        _one_image(image, media_type)
        _, suffix = _image_suffix(media_type)
        fields = {"model": model, "prompt": prompt, "n": "1"}
        file = ("portraitune-input" + suffix, image, media_type)
        response, raw = self._send("/images/edits", None, data=fields, files={"image": file})
        encoded = _first_image(response)
        try:
            output = base64.b64decode(encoded, validate=True)
            inspect_image(output)
        except (ValueError, ImageValidationError):
            raise MalformedResponse(self.name) from None
        return _result(self.name, model, response, image=output, request=raw)

    def _send(
        self,
        route: str,
        body: dict[str, Any] | None,
        *,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> tuple[dict[str, Any], httpx.Response]:
        if not self.settings.openai_api_key:
            raise ProviderError(self.name, "missing_credentials")
        headers = {"Authorization": f"Bearer {self.settings.openai_api_key.get_secret_value()}"}
        with httpx.Client(
            timeout=self.settings.timeout_seconds, transport=self.transport
        ) as client:
            return post(
                self.name, client, self._base + route, self.settings.max_retries,
                headers=headers, json_body=body, data=data, files=files,
            )


def _require_key(settings: Settings) -> None:
    if not settings.openai_api_key:
        raise ProviderError("openai", "missing_credentials")


def _one_image(image: bytes, media_type: str) -> None:
    _, actual_type, _ = inspect_image(image)
    if actual_type != media_type:
        raise ProviderError("openai", "invalid_image_type")


def _image_suffix(media_type: str) -> tuple[str, str]:
    values = {
        "image/jpeg": (".jpg", ".jpg"),
        "image/png": (".png", ".png"),
        "image/webp": (".webp", ".webp"),
    }
    if media_type not in values:
        raise UnsupportedCapability("openai", f"input media type {media_type}")
    return values[media_type]


def _response_text(response: dict[str, Any]) -> str:
    direct = response.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct
    output = response.get("output")
    if isinstance(output, list):
        texts = []
        for item in output:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "output_text":
                    continue
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)
        if texts and "".join(texts).strip():
            return "".join(texts)
    raise MalformedResponse("openai")


def _first_image(response: dict[str, Any]) -> str:
    data = response.get("data")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        value = data[0].get("b64_json")
        if isinstance(value, str) and value:
            return value
    raise MalformedResponse("openai")


def _result(
    provider: str,
    requested: str,
    response: dict[str, Any],
    *,
    request: httpx.Response,
    text: str | None = None,
    image: bytes | None = None,
) -> ProviderResult:
    usage = response.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    return ProviderResult(
        provider=provider,
        requested_model=requested,
        served_model=_optional_string(response.get("model")),
        text=text,
        image=image,
        input_tokens=_nonnegative_int(usage.get("input_tokens")),
        output_tokens=_nonnegative_int(usage.get("output_tokens")),
        cost_usd=_cost(response, usage),
        provider_request_id=_optional_string(
            response.get("id") or request.headers.get("x-request-id")
        ),
    )


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _nonnegative_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _cost(response: dict[str, Any], usage: dict[str, Any]):
    from decimal import Decimal, InvalidOperation

    value = usage.get("cost_usd", response.get("cost_usd"))
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            return None
        return amount if amount >= 0 else None
    return None
