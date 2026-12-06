from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time

from alembic import command
from alembic.config import Config as AlembicConfig
import httpx
import pytest


def _infra_enabled() -> bool:
    db_url = os.getenv("MODEL_GATEWAY_DATABASE_URL", "").strip()
    redis_url = os.getenv("MODEL_GATEWAY_REDIS_URL", "").strip()
    return db_url.startswith(("postgres://", "postgresql")) and bool(redis_url)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.infra
@pytest.mark.skipif(
    not _infra_enabled(),
    reason="Requires live PostgreSQL (MODEL_GATEWAY_DATABASE_URL) and Redis (MODEL_GATEWAY_REDIS_URL)",
)
def test_multi_worker_uvicorn_with_real_postgres_and_redis():
    alembic_cfg = AlembicConfig("alembic.ini")
    command.upgrade(alembic_cfg, "head")

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    api_key = "infra-live-test-key-at-least-32-chars"
    admin_key = "infra-admin-test-key-at-least-32-chars"

    env = os.environ.copy()
    env.update(
        {
            "MODEL_GATEWAY_ENV": "production",
            "MODEL_GATEWAY_API_KEYS": api_key,
            "MODEL_GATEWAY_ADMIN_API_KEYS": admin_key,
            "MODEL_GATEWAY_PRIMARY_PROVIDER": "mock",
            "MODEL_GATEWAY_RATE_LIMIT_REQUESTS": "5",
            "MODEL_GATEWAY_RATE_LIMIT_WINDOW_SECONDS": "60",
            "MODEL_GATEWAY_DB_AUTO_CREATE": "false",
        }
    )

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "2",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20.0
        ready_body = None
        while time.monotonic() < deadline:
            try:
                res = httpx.get(f"{base_url}/health/ready", timeout=1.5)
                if res.status_code == 200:
                    ready_body = res.json()
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.25)

        assert ready_body is not None, f"Multi-worker server did not become ready: {proc.stderr.read() if proc.poll() else ''}"
        assert ready_body["components"] == {"providers": True, "event_store": True, "redis": True}

        headers = {"Authorization": f"Bearer {api_key}"}
        admin_headers = {"Authorization": f"Bearer {admin_key}"}

        # Avoid crossing a 60s fixed-window boundary mid-burst.
        if time.time() % 60 > 55:
            time.sleep(6.0)

        async def burst():
            async with httpx.AsyncClient(timeout=5.0) as client:
                tasks = [
                    client.post(
                        f"{base_url}/v1/chat/completions",
                        headers=headers,
                        json={"model": "mock", "messages": [{"role": "user", "content": f"infra {idx}"}]},
                    )
                    for idx in range(7)
                ]
                return await asyncio.gather(*tasks)

        responses = asyncio.run(burst())
        codes = [r.status_code for r in responses]
        assert codes.count(200) == 5
        assert codes.count(429) == 2

        assert httpx.get(f"{base_url}/admin/events", headers=headers, timeout=5.0).status_code == 403
        events_res = httpx.get(f"{base_url}/admin/events", headers=admin_headers, timeout=5.0)
        assert events_res.status_code == 200
        events = events_res.json()["events"]
        assert len(events) >= 5
        assert all("infra " not in str(e) for e in events)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
