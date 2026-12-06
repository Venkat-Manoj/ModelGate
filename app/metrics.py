from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)


class GatewayMetrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "modelgate_requests_total",
            "Total gateway requests",
            ["provider", "status"],
            registry=self.registry,
        )
        self.latency = Histogram(
            "modelgate_request_latency_seconds",
            "Gateway request latency",
            ["provider"],
            registry=self.registry,
        )
        self.provider_calls = Counter(
            "modelgate_provider_calls_total",
            "Provider attempts",
            ["provider", "outcome"],
            registry=self.registry,
        )
        self.provider_latency = Histogram(
            "modelgate_provider_latency_seconds",
            "Provider attempt latency",
            ["provider"],
            registry=self.registry,
        )
        self.provider_retries = Counter(
            "modelgate_provider_retries_total",
            "Retry attempts before giving up or falling back",
            ["provider"],
            registry=self.registry,
        )
        self.fallback_calls = Counter(
            "modelgate_fallback_calls_total",
            "Fallback routing activations",
            ["from_provider", "to_provider"],
            registry=self.registry,
        )
        self.rate_limit_rejections = Counter(
            "modelgate_rate_limit_rejections_total",
            "Total requests rejected by rate limiting",
            ["backend"],
            registry=self.registry,
        )
        self.circuit_open = Gauge(
            "modelgate_circuit_open",
            "Circuit state per provider (1 when open, 0 when closed)",
            ["provider"],
            registry=self.registry,
        )

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
