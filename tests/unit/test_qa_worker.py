import asyncio

import pytest

from wechat_ops.qa.worker import QAWorker


class IdleService:
    def __init__(self) -> None:
        self.calls = 0

    async def execute_next(self, worker_id: str):
        self.calls += 1
        assert worker_id == "worker-test"
        return None


class FailOnceService:
    def __init__(self, stop_event: asyncio.Event) -> None:
        self.calls = 0
        self._stop_event = stop_event

    async def execute_next(self, worker_id: str):
        self.calls += 1
        assert worker_id == "worker-test"
        if self.calls == 1:
            raise RuntimeError("模拟 Worker 执行异常")
        self._stop_event.set()
        return None


async def test_qa_worker_stops_promptly_while_idle() -> None:
    stop_event = asyncio.Event()
    worker = QAWorker(
        service=IdleService(),  # type: ignore[arg-type]
        worker_id="worker-test",
        poll_interval_seconds=0.2,
    )

    task = asyncio.create_task(worker.run_forever(stop_event))
    await asyncio.sleep(0.03)
    stop_event.set()
    await asyncio.wait_for(task, timeout=0.5)

    assert worker.processed_jobs == 0


async def test_qa_worker_recovers_after_unexpected_execution_error() -> None:
    stop_event = asyncio.Event()
    service = FailOnceService(stop_event)
    worker = QAWorker(
        service=service,  # type: ignore[arg-type]
        worker_id="worker-test",
        poll_interval_seconds=0.01,
    )

    await asyncio.wait_for(worker.run_forever(stop_event), timeout=1)

    assert service.calls == 2
    assert worker.consecutive_errors == 0


def test_qa_worker_rejects_empty_worker_id() -> None:
    with pytest.raises(ValueError, match="worker_id"):
        QAWorker(
            service=IdleService(),  # type: ignore[arg-type]
            worker_id="",
        )
