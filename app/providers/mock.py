from __future__ import annotations

import time
import uuid
from app.schemas import ChatMessage


def estimate_tokens(text: str) -> int:
    """A deliberately rough estimate; use provider-reported usage in production."""
    return max(1, (len(text) + 3) // 4)


class MockProvider:
    name = "mock"

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> dict:
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        content = f"[ModelGate mock] Received: {last_user[:max_tokens * 4]}"
        prompt_text = "\n".join(m.content for m in messages)
        prompt_tokens = estimate_tokens(prompt_text)
        completion_tokens = estimate_tokens(content)
        return {
            "id": f"mock-{uuid.uuid4().hex[:12]}",
            "created": int(time.time()),
            "model": model,
            "content": content,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "finish_reason": "stop",
        }
