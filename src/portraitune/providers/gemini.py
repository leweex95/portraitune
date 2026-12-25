"""Gemini Interactions API multimodal analysis and image editing routes."""

import base64
from typing import Any

import httpx

from ..config import Settings
from ..images import ImageValidationError, inspect_image
from .base import ProviderResult, result_from_response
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
            return result_from_response(
                self.name, model, response, raw.headers.get("x-goog-request-id"),
                image=image_bytes,
            )
        text = _output_text(response)
        return result_from_response(
            self.name, model, response, raw.headers.get("x-goog-request-id"), text=text
        )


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
