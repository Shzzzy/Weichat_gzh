import os

import httpx
import pytest


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_TESTS") != "1",
    reason="需要先启动 Docker Compose 基础设施",
)
def test_live_health_endpoint_checks_all_services() -> None:
    response = httpx.get("http://127.0.0.1:8000/healthz", timeout=10.0)

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert {name: item["status"] for name, item in payload["checks"].items()} == {
        "app": "ok",
        "postgres": "ok",
        "redis": "ok",
        "minio": "ok",
    }
