"""Bounded HTTP transport helpers with response-payload redaction."""

import json
import time
from typing import Any

import httpx


class ProviderError(RuntimeError):
    def __init__(self, provider: str, code: str):
        self.provider = provider
        self.code = code
        super().__init__(f"{provider} request failed ({code})")


class MalformedResponse(ProviderError):
    def __init__(self, provider: str):
        super().__init__(provider, "malformed_response")


def post(
    provider: str,
    client: httpx.Client,
    url: str,
    retries: int,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    data: dict[str, str] | None = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
) -> tuple[dict[str, Any], httpx.Response]:
    for attempt in range(retries + 1):
        try:
            response = client.post(
                url, headers=headers, json=json_body, data=data, files=files
            )
        except httpx.TimeoutException:
            raise ProviderError(provider, "timeout") from None
        except httpx.HTTPError:
            raise ProviderError(provider, "transport_error") from None
        if response.status_code == 429:
            delay = _retry_delay(response)
            if attempt < retries and delay is not None:
                time.sleep(delay)
                continue
            raise ProviderError(provider, "rate_limited")
        if response.status_code < 200 or response.status_code >= 300:
            raise ProviderError(provider, f"http_{response.status_code}")
        return _json_object(provider, response), response
    raise ProviderError(provider, "rate_limited")


def _retry_delay(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if 0 <= seconds <= 1 else None


def _json_object(provider: str, response: httpx.Response) -> dict[str, Any]:
    if len(response.content) > 25_000_000:
        raise ProviderError(provider, "response_too_large")
    try:
        value = json.loads(response.content)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise MalformedResponse(provider) from None
    if not isinstance(value, dict):
        raise MalformedResponse(provider)
    return value
