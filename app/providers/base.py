from __future__ import annotations
from typing import Protocol
from app.schemas import ChatMessage


class ChatProvider(Protocol):
    name: str

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float,
        max_tokens: int,
    ) -> dict:
        """Return normalized assistant content and token usage."""
