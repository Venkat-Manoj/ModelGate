from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from app.schemas import ChatMessage
from app.providers.mock import estimate_tokens

logger = logging.getLogger("modelgate.gateway")


class ProviderUnavailable(RuntimeError):
    retryable = False


@dataclass
class CircuitState:
    failures: int = 0
    opened_at: float | None = None
    half_open_probe_in_flight: bool = False


class CircuitBreaker:
    def __init__(self, *, failure_threshold: int, recovery_seconds: int):
        self.failure_threshold = failure_threshold
        self.recovery_seconds = recovery_seconds
        self._states: dict[str, CircuitState] = {}
        self._lock = asyncio.Lock()

    async def allow(self, provider: str) -> bool:
        async with self._lock:
            state = self._states.setdefault(provider, CircuitState())
            if state.opened_at is None:
                return True
            if time.monotonic() - state.opened_at < self.recovery_seconds:
                return False
            # Exactly one caller is allowed to probe recovery after the cooldown.
            if state.half_open_probe_in_flight:
                return False
            state.half_open_probe_in_flight = True
            return True

    async def success(self, provider: str) -> None:
        async with self._lock:
            self._states[provider] = CircuitState()

    async def failure(self, provider: str) -> None:
        async with self._lock:
            state = self._states.setdefault(provider, CircuitState())
            state.failures += 1
            if state.half_open_probe_in_flight or state.failures >= self.failure_threshold:
                state.opened_at = time.monotonic()
                state.half_open_probe_in_flight = False

    def snapshot(self) -> dict[str, dict]:
        now = time.monotonic()
        result = {}
        for name, state in self._states.items():
            if state.opened_at is None:
                circuit_state = "closed"
            elif state.half_open_probe_in_flight:
                circuit_state = "half_open_probe"
            elif now - state.opened_at >= self.recovery_seconds:
                circuit_state = "half_open_available"
            else:
                circuit_state = "open"
            result[name] = {"state": circuit_state, "consecutive_failures": state.failures}
        return result


class ModelGateway:
    def __init__(self, *, providers: dict, primary_provider: str, fallback_provider: str | None,
                 max_retries: int, retry_backoff_ms: int, circuit: CircuitBreaker,
                 timeout_seconds: float = 20.0, metrics=None):
        self.providers = providers
        self.primary_provider = primary_provider
        self.fallback_provider = fallback_provider
        self.max_retries = max_retries
        self.retry_backoff_ms = retry_backoff_ms
        self.circuit = circuit
        self.timeout_seconds = timeout_seconds
        self.metrics = metrics

    def route(self, model: str) -> tuple[str, str]:
        if model == "mock" or model.startswith("mock/"):
            return "mock", model.split("/", 1)[1] if "/" in model else "mock"
        if model.startswith("openai/"):
            return "openai_compatible", model.split("/", 1)[1]
        return self.primary_provider, model

    async def _call_provider(self, provider_name: str, *, model: str, messages: list[ChatMessage],
                             temperature: float, max_tokens: int) -> dict:
        provider = self.providers.get(provider_name)
        if provider is None:
            raise ProviderUnavailable(f"Provider '{provider_name}' is not configured")
        if not await self.circuit.allow(provider_name):
            raise ProviderUnavailable(f"Provider '{provider_name}' circuit is open")

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            started = time.perf_counter()
            try:
                result = await asyncio.wait_for(
                    provider.complete(model=model, messages=messages, temperature=temperature, max_tokens=max_tokens),
                    timeout=self.timeout_seconds,
                )
                if not isinstance(result, dict) or not isinstance(result.get("content"), str):
                    raise ProviderUnavailable("Provider returned an invalid response")
                try:
                    prompt_tokens = result.get("prompt_tokens")
                    completion_tokens = result.get("completion_tokens")
                    prompt_tokens = (estimate_tokens("\n".join(m.content for m in messages))
                                     if prompt_tokens is None else int(prompt_tokens))
                    completion_tokens = (estimate_tokens(result["content"])
                                         if completion_tokens is None else int(completion_tokens))
                    created = int(result.get("created", time.time()))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ProviderUnavailable("Provider returned invalid usage metadata") from exc
                if prompt_tokens < 0 or completion_tokens < 0:
                    raise ProviderUnavailable("Provider returned invalid usage metadata")
                if not isinstance(result.get("id", ""), str) or not isinstance(result.get("model", model), str):
                    raise ProviderUnavailable("Provider returned invalid response metadata")
                if not isinstance(result.get("finish_reason", "stop"), str):
                    raise ProviderUnavailable("Provider returned invalid response metadata")
                result["prompt_tokens"] = prompt_tokens
                result["completion_tokens"] = completion_tokens
                result["created"] = created
                await self.circuit.success(provider_name)
                if self.metrics:
                    self.metrics.provider_calls.labels(provider=provider_name, outcome="success").inc()
                    self.metrics.provider_latency.labels(provider=provider_name).observe(time.perf_counter() - started)
                return result
            except asyncio.CancelledError:
                await self.circuit.failure(provider_name)
                raise
            except Exception as exc:  # provider boundary: normalize failure for fallback
                last_error = exc
                if self.metrics:
                    self.metrics.provider_calls.labels(provider=provider_name, outcome="error").inc()
                    self.metrics.provider_latency.labels(provider=provider_name).observe(time.perf_counter() - started)
                logger.warning("provider_attempt_failed", extra={
                    "provider": provider_name, "attempt": attempt + 1,
                    "error_type": type(exc).__name__,
                })
                if getattr(exc, "retryable", True) is False:
                    break
                if attempt < self.max_retries:
                    backoff = (self.retry_backoff_ms / 1000) * (attempt + 1)
                    retry_after = getattr(exc, "retry_after", None)
                    if isinstance(retry_after, (int, float)) and retry_after > backoff:
                        backoff = float(retry_after)
                    if backoff > 0:
                        await asyncio.sleep(backoff)
        # Count one failed provider request after its retry budget is exhausted.
        await self.circuit.failure(provider_name)
        raise ProviderUnavailable(f"Provider '{provider_name}' failed: {type(last_error).__name__}") from last_error

    async def complete(self, *, model: str, messages: list[ChatMessage], temperature: float,
                       max_tokens: int) -> tuple[str, dict]:
        primary, upstream_model = self.route(model)
        try:
            result = await self._call_provider(
                primary, model=upstream_model, messages=messages,
                temperature=temperature, max_tokens=max_tokens,
            )
            return primary, result
        except ProviderUnavailable:
            if not self.fallback_provider or self.fallback_provider == primary:
                raise
            result = await self._call_provider(
                self.fallback_provider, model=upstream_model, messages=messages,
                temperature=temperature, max_tokens=max_tokens,
            )
            return self.fallback_provider, result
