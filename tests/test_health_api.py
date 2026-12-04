from datetime import UTC, datetime
from typing import Literal

import httpx

from wechat_ops.config import Settings
from wechat_ops.health import DependencyStatus, HealthReport, HealthService, MinioProbe
from wechat_ops.main import create_app


class StubHealthService:
    def __init__(self, report: HealthReport) -> None:
        self.report = report

    async def check(self) -> HealthReport:
        return self.report


class HealthyProbe:
    async def check(self) -> None:
        return None


def _report(status: Literal["ok", "degraded"]) -> HealthReport:
    dependency_status = "ok" if status == "ok" else "error"
    return HealthReport(
        status=status,
        checks={
            "app": DependencyStatus(status="ok"),
            "postgres": DependencyStatus(
                status="ok" if status == "ok" else dependency_status,
                detail=None if status == "ok" else "check failed",
            ),
            "redis": DependencyStatus(status="ok"),
            "minio": DependencyStatus(status="ok"),
        },
        checked_at=datetime.now(UTC),
    )


async def test_healthz_returns_200_when_all_dependencies_are_healthy(
    test_settings: Settings,
) -> None:
    app = create_app(
        settings=test_settings,
        health_service=StubHealthService(_report("ok")),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["checks"]["postgres"]["status"] == "ok"


async def test_healthz_returns_503_when_dependency_is_unavailable(
    test_settings: Settings,
) -> None:
    app = create_app(
        settings=test_settings,
        health_service=StubHealthService(_report("degraded")),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
    assert response.json()["checks"]["postgres"] == {
        "status": "error",
        "detail": "check failed",
    }


async def test_healthz_returns_503_when_minio_is_not_ready(
    test_settings: Settings,
) -> None:
    requested_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(503, request=request)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    health_service = HealthService(
        {
            "app": HealthyProbe(),
            "postgres": HealthyProbe(),
            "redis": HealthyProbe(),
            "minio": MinioProbe(http_client, "http://minio:9000", 1.0),
        }
    )
    app = create_app(settings=test_settings, health_service=health_service)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")
    await http_client.aclose()

    assert response.status_code == 503
    assert response.json()["checks"]["minio"]["status"] == "error"
    assert requested_urls == ["http://minio:9000/minio/health/ready"]
