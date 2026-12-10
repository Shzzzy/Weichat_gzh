import asyncio
import logging
import os
import signal
import socket
from collections.abc import Callable

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from wechat_ops.config import Settings, get_settings
from wechat_ops.model_providers.factory import build_model_provider
from wechat_ops.qa.service import ArticleQAService, QAResult

logger = logging.getLogger(__name__)


class QAWorker:
    """轮询数据库 QA 队列，异常后继续运行，不保存内存任务状态。"""

    def __init__(
        self,
        service: ArticleQAService,
        *,
        worker_id: str,
        poll_interval_seconds: float = 1.0,
    ) -> None:
        if not worker_id:
            raise ValueError("worker_id 不能为空")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds 必须大于零")
        self._service = service
        self._worker_id = worker_id
        self._poll_interval_seconds = poll_interval_seconds
        self._processed_jobs = 0
        self._consecutive_errors = 0

    @property
    def processed_jobs(self) -> int:
        return self._processed_jobs

    @property
    def consecutive_errors(self) -> int:
        return self._consecutive_errors

    async def run_once(self) -> QAResult | None:
        result = await self._service.execute_next(self._worker_id)
        if result is not None:
            self._processed_jobs += 1
        return result

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                result = await self.run_once()
                self._consecutive_errors = 0
            except Exception:
                self._consecutive_errors += 1
                logger.exception("QA Worker 执行异常，将在下一轮重试")
                await self._wait_for_next_poll(stop_event)
                continue
            if result is None:
                await self._wait_for_next_poll(stop_event)

    async def _wait_for_next_poll(self, stop_event: asyncio.Event) -> None:
        if stop_event.is_set():
            return
        try:
            await asyncio.wait_for(
                stop_event.wait(),
                timeout=self._poll_interval_seconds,
            )
        except TimeoutError:
            return


def _install_stop_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    stop_event: asyncio.Event,
) -> Callable[[], None]:
    installed: list[signal.Signals] = []
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop_event.set)
        except (NotImplementedError, RuntimeError):
            continue
        installed.append(signum)

    def remove() -> None:
        for signum in installed:
            loop.remove_signal_handler(signum)

    return remove


async def _run_worker(settings: Settings) -> None:
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args={"connect_timeout": int(settings.healthcheck_timeout_seconds)},
    )
    runtime = build_model_provider(settings)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    qa_service = ArticleQAService(
        session_factory=session_factory,
        provider=runtime.provider,
    )
    worker_id = settings.qa_worker_id or f"{socket.gethostname()}:{os.getpid()}"
    worker = QAWorker(
        service=qa_service,
        worker_id=worker_id,
        poll_interval_seconds=settings.qa_worker_poll_seconds,
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    remove_signal_handlers = _install_stop_signal_handlers(loop, stop_event)
    try:
        logger.info("QA Worker 已启动: %s", worker_id)
        await worker.run_forever(stop_event)
    finally:
        remove_signal_handlers()
        await runtime.close()
        await engine.dispose()
        logger.info("QA Worker 已退出: %s", worker_id)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(_run_worker(get_settings()))


if __name__ == "__main__":
    main()
