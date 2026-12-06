from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=100_000)


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(default="mock", min_length=1, max_length=200)
    messages: list[ChatMessage] = Field(min_length=1, max_length=100)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=512, ge=1, le=8192)
    stream: bool = False

    @model_validator(mode="after")
    def validate_total_content(self) -> "ChatCompletionRequest":
        if "/" in self.model and not self.model.split("/", 1)[1].strip():
            raise ValueError("Model identifier after provider prefix must not be empty")
        if sum(len(message.content) for message in self.messages) > 200_000:
            raise ValueError("Combined message content must not exceed 200000 characters")
        return self


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ChatChoice(BaseModel):
    index: int
    message: ChatMessage
    finish_reason: str = "stop"


class ChatCompletionResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[ChatChoice]
    usage: Usage
    provider: str
    request_id: str


class ErrorResponse(BaseModel):
    detail: str
