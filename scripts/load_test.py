"""Repeatable async HTTP load check against the local mock route."""
from __future__ import annotations

import argparse
import asyncio
import math
import statistics
import time

import httpx


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)] if ordered else 0.0


async def run(args: argparse.Namespace) -> dict:
    semaphore = asyncio.Semaphore(args.concurrency)
    latencies: list[float] = []
    errors = 0
    headers = {"Authorization": f"Bearer {args.api_key}"}
    payload = {"model": "mock", "messages": [{"role": "user", "content": "load check"}]}
    limits = httpx.Limits(max_connections=args.concurrency)

    async with httpx.AsyncClient(timeout=args.timeout, limits=limits) as client:
        async def request_once() -> None:
            nonlocal errors
            async with semaphore:
                started = time.perf_counter()
                try:
                    response = await client.post(
                        f"{args.url.rstrip('/')}/v1/chat/completions",
                        headers=headers, json=payload,
                    )
                    latencies.append(time.perf_counter() - started)
                    if response.status_code != 200:
                        errors += 1
                except httpx.HTTPError:
                    latencies.append(time.perf_counter() - started)
                    errors += 1

        started = time.perf_counter()
        await asyncio.gather(*(request_once() for _ in range(args.requests)))
        elapsed = time.perf_counter() - started

    return {
        "url": args.url,
        "requests": args.requests,
        "concurrency": args.concurrency,
        "elapsed_seconds": round(elapsed, 4),
        "throughput_requests_per_second": round(args.requests / elapsed, 2) if elapsed else 0,
        "average_latency_ms": round(statistics.fmean(latencies) * 1000, 2) if latencies else 0,
        "p50_latency_ms": round(percentile(latencies, 0.50) * 1000, 2),
        "p95_latency_ms": round(percentile(latencies, 0.95) * 1000, 2),
        "p99_latency_ms": round(percentile(latencies, 0.99) * 1000, 2),
        "errors": errors,
        "error_rate_percent": round(errors * 100 / args.requests, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--requests", type=int, default=500)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=10)
    args = parser.parse_args()
    if args.requests < 1 or args.concurrency < 1 or args.timeout <= 0:
        parser.error("requests, concurrency, and timeout must be positive")
    print(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
