from __future__ import annotations

import time
import uuid
import httpx
from app.schemas import ChatMessage


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class OpenAICompatibleProvider:
    """Adapter for OpenAI-compatible chat-completions endpoints (for example Groq)."""
    name = "openai_compatible"

    def __init__(self, *, base_url: str, api_key: str, timeout_seconds: float = 20):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> dict:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": [message.model_dump() for message in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            if response.is_error:
                retryable = response.status_code in {408, 425, 429} or response.status_code >= 500
                raise ProviderError(
                    f"Upstream returned HTTP {response.status_code}", retryable=retryable
                )
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("choices"), list) or not data["choices"]:
                raise ProviderError("Upstream response schema is invalid", retryable=False)
            choice = data["choices"][0]
            if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
                raise ProviderError("Upstream response schema is invalid", retryable=False)
            content = choice["message"].get("content")
            if not isinstance(content, str):
                raise ProviderError("Upstream response schema is invalid", retryable=False)
            usage = data.get("usage") or {}
            return {
                "id": data.get("id", f"upstream-{uuid.uuid4().hex[:12]}"),
                "created": data.get("created", int(time.time())),
                "model": data.get("model", model),
                "content": content,
                "prompt_tokens": int(usage.get("prompt_tokens", 0)),
                "completion_tokens": int(usage.get("completion_tokens", 0)),
                "finish_reason": choice.get("finish_reason", "stop"),
            }
        except ProviderError:
            raise
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"Upstream provider request failed: {type(exc).__name__}") from exc
