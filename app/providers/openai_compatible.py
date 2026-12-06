from __future__ import annotations

import math
import time
import uuid
import httpx

from app.schemas import ChatMessage


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        status_code: int | None = None,
        retry_after: float | None = None,
    ):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after = retry_after


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return min(seconds, 5.0)


class OpenAICompatibleProvider:
    """Adapter for OpenAI-compatible chat-completions endpoints (for example Groq)."""

    name = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_seconds: float = 20,
        client: httpx.AsyncClient | None = None,
    ):
        cleaned_url = base_url.strip().rstrip("/")
        if not cleaned_url.startswith(("http://", "https://")):
            raise ValueError("OPENAI_COMPAT_BASE_URL must start with http:// or https://")
        if not api_key or not api_key.strip():
            raise ValueError("OPENAI_COMPAT_API_KEY must not be empty")
        self.base_url = cleaned_url
        self.api_key = api_key.strip()
        self.timeout_seconds = timeout_seconds
        self._client = client

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> dict:
        if not model or not model.strip():
            raise ProviderError("Upstream model name must not be empty", retryable=False)

        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": model.strip(),
            "messages": [message.model_dump() for message in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}

        try:
            if self._client is not None:
                response = await self._client.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout_seconds,
                )
            else:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    response = await client.post(url, json=payload, headers=headers)

            if response.is_error:
                status = response.status_code
                retry_after = None
                if status in {401, 403}:
                    raise ProviderError(
                        f"Upstream authentication failed (HTTP {status})",
                        retryable=False,
                        status_code=status,
                    )
                if status in {408, 425, 429} or status >= 500:
                    resp_headers = getattr(response, "headers", None)
                    if status == 429 and resp_headers is not None:
                        retry_after = _parse_retry_after(resp_headers.get("Retry-After"))
                    raise ProviderError(
                        f"Upstream returned HTTP {status}",
                        retryable=True,
                        status_code=status,
                        retry_after=retry_after,
                    )
                raise ProviderError(
                    f"Upstream rejected request (HTTP {status})",
                    retryable=False,
                    status_code=status,
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise ProviderError("Upstream returned invalid JSON", retryable=False) from exc

            if not isinstance(data, dict) or not isinstance(data.get("choices"), list) or not data["choices"]:
                raise ProviderError("Upstream response schema is invalid", retryable=False)
            choice = data["choices"][0]
            if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
                raise ProviderError("Upstream response schema is invalid", retryable=False)
            content = choice["message"].get("content")
            if not isinstance(content, str):
                raise ProviderError("Upstream response schema is invalid", retryable=False)

            raw_usage = data.get("usage")
            usage = raw_usage if isinstance(raw_usage, dict) else {}
            raw_prompt_tokens = usage.get("prompt_tokens")
            raw_completion_tokens = usage.get("completion_tokens")

            try:
                prompt_tokens = int(raw_prompt_tokens) if raw_prompt_tokens is not None else None
                completion_tokens = int(raw_completion_tokens) if raw_completion_tokens is not None else None
            except (TypeError, ValueError, OverflowError) as exc:
                raise ProviderError("Upstream usage metadata is invalid", retryable=False) from exc

            return {
                "id": data.get("id") or f"upstream-{uuid.uuid4().hex[:12]}",
                "created": data.get("created") or int(time.time()),
                "model": data.get("model") or model,
                "content": content,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "finish_reason": choice.get("finish_reason") or "stop",
            }
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError("Upstream provider request timed out", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Upstream provider transport failed: {type(exc).__name__}", retryable=True
            ) from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(
                f"Upstream provider response failed: {type(exc).__name__}", retryable=False
            ) from exc
