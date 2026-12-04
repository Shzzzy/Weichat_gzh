import asyncio
from typing import Any

import pytest

from wechat_ops.health import HealthService


class HealthyProbe:
    async def check(self) -> None:
        return None


class FailingProbe:
    def __init__(self, message: str = "connection refused") -> None:
        self.message = message

    async def check(self) -> None:
        raise RuntimeError(self.message)


class SlowProbe:
    async def check(self) -> None:
        await asyncio.sleep(0.1)


class CancellingProbe:
    async def check(self) -> None:
        raise asyncio.CancelledError


def _healthy_probes() -> dict[str, Any]:
    return {
        "app": HealthyProbe(),
        "postgres": HealthyProbe(),
        "redis": HealthyProbe(),
        "minio": HealthyProbe(),
    }


async def test_health_service_reports_all_dependencies_healthy() -> None:
    report = await HealthService(_healthy_probes()).check()

    assert report.status == "ok"
    assert set(report.checks) == {"app", "postgres", "redis", "minio"}
    assert all(check.status == "ok" for check in report.checks.values())


async def test_health_service_reports_degraded_without_leaking_exception_details() -> None:
    probes = _healthy_probes()
    probes["postgres"] = FailingProbe("password=super-secret")

    report = await HealthService(probes).check()

    assert report.status == "degraded"
    assert report.checks["postgres"].status == "error"
    assert report.checks["postgres"].detail == "check failed"
    assert "super-secret" not in report.model_dump_json()


async def test_health_service_times_out_slow_dependency() -> None:
    probes = _healthy_probes()
    probes["minio"] = SlowProbe()

    report = await HealthService(probes, timeout_seconds=0.01).check()

    assert report.status == "degraded"
    assert report.checks["minio"].model_dump() == {
        "status": "error",
        "detail": "check failed",
    }


async def test_health_service_propagates_cancellation() -> None:
    probes = _healthy_probes()
    probes["redis"] = CancellingProbe()

    with pytest.raises(asyncio.CancelledError):
        await HealthService(probes).check()
