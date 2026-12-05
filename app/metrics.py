from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST


class GatewayMetrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "modelgate_requests_total", "Total gateway requests", ["provider", "status"], registry=self.registry
        )
        self.latency = Histogram(
            "modelgate_request_latency_seconds", "Gateway request latency", ["provider"], registry=self.registry
        )
        self.provider_calls = Counter(
            "modelgate_provider_calls_total", "Provider attempts", ["provider", "outcome"], registry=self.registry
        )
        self.provider_latency = Histogram(
            "modelgate_provider_latency_seconds", "Provider attempt latency", ["provider"], registry=self.registry
        )

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
