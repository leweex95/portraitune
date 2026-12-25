"""Gemini Interactions API multimodal analysis and image editing routes."""

import base64
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from ..config import Settings
from ..images import ImageValidationError, inspect_image
from .base import ProviderResult
from .http import MalformedResponse, ProviderError, post


class GeminiProvider:
    name = "gemini"
    _endpoint = "https://generativelanguage.googleapis.com/v1beta/interactions"

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def analyze(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        return self._invoke(model, prompt, image, media_type, editing=False)

    def edit(self, model: str, prompt: str, image: bytes, media_type: str) -> ProviderResult:
        return self._invoke(model, prompt, image, media_type, editing=True)

    def _invoke(
        self, model: str, prompt: str, image: bytes, media_type: str, *, editing: bool
    ) -> ProviderResult:
        if not self.settings.gemini_api_key:
            raise ProviderError(self.name, "missing_credentials")
        _, actual_type, _ = inspect_image(image)
        if actual_type != media_type:
            raise ProviderError(self.name, "invalid_image_type")
        image_part = {
            "type": "image",
            "mime_type": media_type,
            "data": base64.b64encode(image).decode("ascii"),
        }
        text_part = {"type": "text", "text": prompt}
        body: dict[str, Any] = {"model": model, "input": [text_part, image_part]}
        if editing:
            body["response_format"] = {"type": "image", "mime_type": "image/png"}
        with httpx.Client(
            timeout=self.settings.timeout_seconds, transport=self.transport
        ) as client:
            response, raw = post(
                self.name, client, self._endpoint, self.settings.max_retries,
                headers={
                    "x-goog-api-key": self.settings.gemini_api_key.get_secret_value(),
                    "Content-Type": "application/json",
                    "Api-Revision": "2026-05-20",
                },
                json_body=body,
            )
        if editing:
            image_bytes = _output_image(response)
            try:
                inspect_image(image_bytes)
            except ImageValidationError:
                raise MalformedResponse(self.name) from None
            return _result(self.name, model, response, raw, image=image_bytes)
        text = _output_text(response)
        return _result(self.name, model, response, raw, text=text)


def _output_image(response: dict[str, Any]) -> bytes:
    candidates: list[str] = []
    image = response.get("output_image")
    if isinstance(image, dict) and isinstance(image.get("data"), str):
        candidates.append(image["data"])
    steps = response.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict) or step.get("type") != "model_output":
                continue
            for item in step.get("content", []):
                if isinstance(item, dict) and item.get("type") == "image":
                    if isinstance(item.get("data"), str):
                        candidates.append(item["data"])
    for candidate in candidates:
        try:
            return base64.b64decode(candidate, validate=True)
        except ValueError:
            continue
    raise MalformedResponse("gemini")


def _output_text(response: dict[str, Any]) -> str:
    text = response.get("output_text")
    if isinstance(text, str) and text.strip():
        return text
    steps = response.get("steps")
    if isinstance(steps, list):
        texts = []
        for step in steps:
            if not isinstance(step, dict) or step.get("type") != "model_output":
                continue
            content = step.get("content")
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict) or item.get("type") != "text":
                    continue
                text = item.get("text")
                if isinstance(text, str):
                    texts.append(text)
        if texts and "".join(texts).strip():
            return "".join(texts)
    raise MalformedResponse("gemini")


def _result(
    provider: str, requested: str, response: dict[str, Any], raw: httpx.Response,
    *, text: str | None = None, image: bytes | None = None,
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
            response.get("id") or raw.headers.get("x-goog-request-id")
        ),
    )


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _nonnegative_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _cost(response: dict[str, Any], usage: dict[str, Any]) -> Decimal | None:
    value = usage.get("cost_usd", response.get("cost_usd"))
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            return None
        return amount if amount >= 0 else None
    return None
