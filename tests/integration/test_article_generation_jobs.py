import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.support.storage import MemoryObjectStorage
from wechat_ops.domain.versioning import ArticleSnapshot, compute_snapshot_hash
from wechat_ops.generation.schemas import GenerationJobRequest
from wechat_ops.generation.service import (
    ArticleGenerationService,
    GenerationJobConflictError,
    JobLeaseLostError,
)
from wechat_ops.media.image_processor import ImageProcessor
from wechat_ops.media.image_service import ImageIngestionService
from wechat_ops.model_providers.base import ImageGenerationRequest
from wechat_ops.model_providers.fake import FakeBehavior, FakeModelProvider
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import Article, ArticleAsset, ArticleBrief, ArticleVersion
from wechat_ops.models.file import StoredFile
from wechat_ops.models.job import Job, JobEvent, JobStatus
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService


def _outline_response() -> dict[str, object]:
    return {
        "thesis": "猫踩奶来自幼年舒适记忆和安全感。",
        "sections": [
            {
                "heading": "踩奶是什么",
                "purpose": "解释行为表现",
                "key_points": ["前爪交替按压", "常见于柔软表面"],
            },
            {
                "heading": "常见原因",
                "purpose": "说明科学解释",
                "key_points": ["幼年哺乳记忆", "气味与安全感"],
            },
        ],
    }


def _metadata_response() -> dict[str, object]:
    return {
        "title": "猫为什么总爱踩奶",
        "summary": "从动物行为角度解释猫咪踩奶的常见原因。",
        "cover_prompt": "一只橘猫在柔软毛毯上踩奶，温暖自然光，科学科普风格",
    }


def _service(
    session_factory,
    storage: MemoryObjectStorage,
    *,
    clock: "MutableClock",
    provider: object | None = None,
    service_cls: type[ArticleGenerationService] = ArticleGenerationService,
    job_type: str | None = None,
    behaviors: list[FakeBehavior] | None = None,
    structured_responses: list[dict[str, object]] | None = None,
    lease_seconds: float = 300,
    renewal_interval_seconds: float | None = None,
) -> ArticleGenerationService:
    model_provider = provider or FakeModelProvider(
        default_text_response="# 猫为什么总爱踩奶\n\n正文内容。",
        structured_responses=structured_responses or [_outline_response(), _metadata_response()],
        behaviors=behaviors or [],
    )
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=storage,
        max_upload_bytes=2 * 1024 * 1024,
    )
    image_service = ImageIngestionService(
        file_service=file_service,
        processor=ImageProcessor(max_width=32, max_height=32),
    )
    return service_cls(
        session_factory=session_factory,
        provider=model_provider,
        image_service=image_service,
        file_service=file_service,
        lease_seconds=lease_seconds,
        job_type=job_type or f"article-generation-test-{uuid4()}",
        renewal_interval_seconds=renewal_interval_seconds,
        clock=clock,
    )


class MutableClock:
    def __init__(self, value: datetime | None = None) -> None:
        self.value = value or datetime(2026, 12, 9, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += timedelta(seconds=seconds)


class DelayedFakeProvider:
    def __init__(
        self,
        delegate: FakeModelProvider,
        *,
        delay_seconds: float,
        release: asyncio.Event | None = None,
        started: asyncio.Event | None = None,
    ) -> None:
        self._delegate = delegate
        self._delay_seconds = delay_seconds
        self._release = release
        self._started = started
        self._blocked_once = False

    async def _wait(self) -> None:
        if self._release is not None and not self._blocked_once:
            self._blocked_once = True
            if self._started is not None:
                self._started.set()
            await self._release.wait()
            return
        await asyncio.sleep(self._delay_seconds)

    async def generate_structured(self, request, output_model):
        await self._wait()
        return await self._delegate.generate_structured(request, output_model)

    async def generate_text(self, request):
        await self._wait()
        return await self._delegate.generate_text(request)

    async def generate_image(self, request):
        await self._wait()
        return await self._delegate.generate_image(request)


class NoHeartbeatService(ArticleGenerationService):
    async def heartbeat(self, claim, *, lease_seconds=None) -> bool:
        return False


class FailingVersionService(ArticleGenerationService):
    async def _persist_generated_version(self, claim, context, generated):
        raise RuntimeError("模拟版本事务失败")


class LeaseLostPersistService(ArticleGenerationService):
    async def _persist_generated_version(self, claim, context, generated):
        raise JobLeaseLostError("模拟持久化前租约丢失")


@pytest_asyncio.fixture
async def generation_environment(migrated_database: str):
    engine = create_async_engine(migrated_database)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    storage = MemoryObjectStorage()
    clock = MutableClock()
    service = _service(session_factory, storage, clock=clock)
    async with session_factory() as session:
        async with session.begin():
            account = AccountProfile(
                name=f"宠物行为研究所-{uuid4()}",
                positioning="基于动物行为学的科学养宠内容",
                style_guide="准确、克制、通俗，不拟人化夸大",
            )
            session.add(account)
        account_id = account.id
    try:
        yield service, session_factory, storage, account_id, clock
    finally:
        await engine.dispose()


def _request(account_id, key: str = "daily-2026-12-09") -> GenerationJobRequest:
    return GenerationJobRequest(
        account_id=account_id,
        idempotency_key=key,
        topic="猫为什么踩奶",
        reader_problem="读者想知道猫咪踩奶是否正常",
        instructions="解释常见原因，不过度拟人化",
        input_snapshot={"test_fixture": "cat-kneading-v1"},
        max_attempts=3,
    )


async def test_create_generation_job_is_idempotent(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, _ = generation_environment
    request = _request(account_id)

    first = await service.create_job(request)
    second = await service.create_job(request)

    assert first.id == second.id
    assert first.article_id == second.article_id
    async with session_factory() as session:
        article_count = await session.scalar(
            select(func.count(Article.id)).where(Article.account_id == account_id)
        )
        brief_count = await session.scalar(
            select(func.count(ArticleBrief.id)).where(ArticleBrief.article_id == first.article_id)
        )
        job_count = await session.scalar(
            select(func.count(Job.id)).where(
                Job.job_type == service.job_type,
                Job.idempotency_key == request.idempotency_key,
            )
        )
        event_count = await session.scalar(
            select(func.count(JobEvent.id)).where(JobEvent.job_id == first.id)
        )
    assert article_count == 1
    assert brief_count == 1
    assert job_count == 1
    assert event_count == 1


async def test_concurrent_job_creation_uses_one_article_and_job(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, _ = generation_environment
    request = _request(account_id, key=f"concurrent-{uuid4()}")

    first, second = await asyncio.gather(
        service.create_job(request),
        service.create_job(request),
    )

    assert first.id == second.id
    async with session_factory() as session:
        assert await session.scalar(select(func.count(Job.id)).where(Job.id == first.id)) == 1
        assert (
            await session.scalar(
                select(func.count(Article.id)).where(Article.id == first.article_id)
            )
            == 1
        )


async def test_same_idempotency_key_rejects_different_request(
    generation_environment,
) -> None:
    service, _, _, account_id, _ = generation_environment
    request = _request(account_id, key=f"conflict-{uuid4()}")
    await service.create_job(request)
    conflicting = GenerationJobRequest(
        account_id=account_id,
        idempotency_key=request.idempotency_key,
        topic="另一个选题",
        reader_problem=request.reader_problem,
        instructions=request.instructions,
        input_snapshot=request.input_snapshot,
    )

    with pytest.raises(GenerationJobConflictError):
        await service.create_job(conflicting)


async def test_claim_and_execute_persist_complete_version(
    generation_environment,
) -> None:
    service, session_factory, storage, account_id, clock = generation_environment
    job = await service.create_job(_request(account_id))

    claim = await service.claim_next("worker-1")
    assert claim is not None
    assert claim.job_id == job.id
    result = await service.execute(claim)

    assert result.created_new_version is True
    async with session_factory() as session:
        stored_job = await session.get(Job, job.id)
        article = await session.get(Article, job.article_id)
        version = await session.get(ArticleVersion, result.version_id)
        asset = (
            await session.execute(
                select(ArticleAsset).where(ArticleAsset.article_version_id == version.id)
            )
        ).scalar_one()
        asset_file = await session.get(StoredFile, asset.stored_file_id)
        generated_files = (
            (
                await session.execute(
                    select(StoredFile)
                    .where(StoredFile.generation_job_id == job.id)
                    .order_by(StoredFile.generation_role)
                )
            )
            .scalars()
            .all()
        )
        event_types = (
            (
                await session.execute(
                    select(JobEvent.event_type)
                    .where(JobEvent.job_id == job.id)
                    .order_by(JobEvent.created_at)
                )
            )
            .scalars()
            .all()
        )

    assert stored_job is not None
    assert stored_job.status is JobStatus.SUCCEEDED
    assert stored_job.article_version_id == version.id
    assert stored_job.lease_token is None
    assert article is not None
    assert article.current_version_id == version.id
    assert version.version_no == 1
    assert version.title == "猫为什么总爱踩奶"
    assert version.summary.startswith("从动物行为角度")
    assert version.markdown_body.startswith("# 猫为什么总爱踩奶")
    assert version.renderer_version == "t04-unrendered"
    assert version.rendered_html == ""
    assert version.generation_job_id == job.id
    assert asset.asset_type.value == "cover"
    assert asset.width <= 32
    assert asset.height <= 32
    assert asset_file is not None
    assert {file.generation_role for file in generated_files} == {
        "cover_original",
        "cover_processed",
    }
    assert all(file.generation_attempt == 1 for file in generated_files)
    assert len(storage.objects) >= 1
    assert {"created", "claimed", "succeeded"}.issubset(set(event_types))

    snapshot = ArticleSnapshot(
        title=version.title,
        summary=version.summary,
        markdown_body=version.markdown_body,
        disclosure=version.disclosure,
        image_hashes=(asset_file.sha256,),
        source_snapshot_hashes=(),
    )
    assert version.snapshot_hash == compute_snapshot_hash(snapshot)

    cleanup = await service.cleanup_generation_files(job.id, generation_attempt=1)
    assert cleanup.deleted_file_ids == ()
    assert len(cleanup.retained_used_file_ids) == 2


async def test_duplicate_execution_returns_existing_version(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, _ = generation_environment
    job = await service.create_job(_request(account_id, key=f"duplicate-{uuid4()}"))
    claim = await service.claim_next("worker-1")
    assert claim is not None
    first = await service.execute(claim)
    second = await service.execute(claim)

    assert second.version_id == first.version_id
    assert second.created_new_version is False
    async with session_factory() as session:
        version_count = await session.scalar(
            select(func.count(ArticleVersion.id)).where(ArticleVersion.generation_job_id == job.id)
        )
    assert version_count == 1


async def test_generation_job_link_is_immutable(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, _ = generation_environment
    await service.create_job(_request(account_id, key=f"immutable-{uuid4()}"))
    claim = await service.claim_next("worker-1")
    assert claim is not None
    result = await service.execute(claim)

    async with session_factory() as session:
        with pytest.raises(DBAPIError, match="article version content is immutable"):
            async with session.begin_nested():
                await session.execute(
                    update(ArticleVersion)
                    .where(ArticleVersion.id == result.version_id)
                    .values(generation_job_id=uuid4())
                )


async def test_retryable_failure_schedules_retry_without_version(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, clock = generation_environment
    storage = generation_environment[2]
    retry_service = _service(
        session_factory,
        storage,
        clock=clock,
        job_type=service.job_type,
        behaviors=[FakeBehavior.RETRYABLE_FAILURE, FakeBehavior.SUCCESS],
    )
    job = await retry_service.create_job(_request(account_id, key=f"retry-{uuid4()}"))
    claim = await retry_service.claim_next("worker-1")
    assert claim is not None

    failed = await retry_service.execute(claim)

    assert failed.status is JobStatus.FAILED_RETRYABLE
    async with session_factory() as session:
        stored_job = await session.get(Job, job.id)
        versions = (
            (
                await session.execute(
                    select(ArticleVersion).where(ArticleVersion.article_id == job.article_id)
                )
            )
            .scalars()
            .all()
        )
        event_types = (
            (await session.execute(select(JobEvent.event_type).where(JobEvent.job_id == job.id)))
            .scalars()
            .all()
        )
    assert stored_job is not None
    assert stored_job.next_run_at is not None
    assert stored_job.last_error is not None
    assert versions == []
    assert "retry_scheduled" in event_types
    assert await retry_service.claim_next("worker-2") is None

    clock.value = stored_job.next_run_at + timedelta(seconds=1)
    retry_claim = await retry_service.claim_next("worker-2")
    assert retry_claim is not None
    clock.advance(1)
    succeeded = await retry_service.execute(retry_claim)
    assert succeeded.status is JobStatus.SUCCEEDED


async def test_terminal_model_failure_does_not_retry(
    generation_environment,
) -> None:
    service, session_factory, storage, account_id, clock = generation_environment
    terminal_service = _service(
        session_factory,
        storage,
        clock=clock,
        job_type=service.job_type,
        behaviors=[FakeBehavior.TERMINAL_FAILURE],
    )
    await terminal_service.create_job(_request(account_id, key=f"terminal-{uuid4()}"))
    claim = await terminal_service.claim_next("worker-1")
    assert claim is not None

    result = await terminal_service.execute(claim)

    assert result.status is JobStatus.FAILED_TERMINAL
    async with session_factory() as session:
        event_types = (
            (
                await session.execute(
                    select(JobEvent.event_type).where(JobEvent.job_id == claim.job_id)
                )
            )
            .scalars()
            .all()
        )
    assert "failed" in event_types
    assert await terminal_service.claim_next("worker-2") is None


async def test_expired_lease_is_recovered_and_stale_worker_rejected(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, clock = generation_environment
    job = await service.create_job(_request(account_id, key=f"lease-{uuid4()}"))
    first_claim = await service.claim_next("worker-1")
    assert first_claim is not None

    clock.advance(301)
    second_claim = await service.claim_next("worker-2")
    assert second_claim is not None
    assert second_claim.attempt_count == 2
    with pytest.raises(JobLeaseLostError):
        await service.execute(first_claim)

    clock.advance(1)
    result = await service.execute(second_claim)
    assert result.status is JobStatus.SUCCEEDED
    async with session_factory() as session:
        stored_job = await session.get(Job, job.id)
    assert stored_job is not None
    assert stored_job.attempt_count == 2


async def test_heartbeat_extends_current_lease(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, clock = generation_environment
    job = await service.create_job(_request(account_id, key=f"heartbeat-{uuid4()}"))
    claim = await service.claim_next("worker-1")
    assert claim is not None
    clock.advance(10)
    renewed = await service.heartbeat(claim, lease_seconds=30)

    assert renewed is True
    async with session_factory() as session:
        stored_job = await session.get(Job, job.id)
    assert stored_job is not None
    assert stored_job.lease_expires_at == clock.value + timedelta(seconds=30)


async def test_auto_renewal_allows_long_generation_and_stops_afterward(
    generation_environment,
) -> None:
    service, session_factory, storage, account_id, _ = generation_environment
    provider = DelayedFakeProvider(
        FakeModelProvider(
            default_text_response="# 长任务\n\n正文。",
            structured_responses=[_outline_response(), _metadata_response()],
        ),
        delay_seconds=0.08,
    )
    renewing_service = _service(
        session_factory,
        storage,
        clock=lambda: datetime.now(UTC),
        provider=provider,
        job_type=service.job_type,
        lease_seconds=0.15,
        renewal_interval_seconds=0.03,
    )
    await renewing_service.create_job(_request(account_id, key=f"auto-renew-{uuid4()}"))
    claim = await renewing_service.claim_next("worker-1")
    assert claim is not None

    result = await renewing_service.execute(claim)

    assert result.status is JobStatus.SUCCEEDED
    assert renewing_service.active_renewal_task_count == 0
    await asyncio.sleep(0.1)
    assert renewing_service.active_renewal_task_count == 0


async def test_generation_over_lease_without_renewal_cannot_commit(
    generation_environment,
) -> None:
    service, session_factory, storage, account_id, _ = generation_environment
    provider = DelayedFakeProvider(
        FakeModelProvider(
            default_text_response="# 超时\n\n正文。",
            structured_responses=[_outline_response(), _metadata_response()],
        ),
        delay_seconds=0.12,
    )
    stale_service = _service(
        session_factory,
        storage,
        clock=lambda: datetime.now(UTC),
        provider=provider,
        service_cls=NoHeartbeatService,
        job_type=service.job_type,
        lease_seconds=0.08,
        renewal_interval_seconds=0.02,
    )
    job = await stale_service.create_job(_request(account_id, key=f"no-renew-{uuid4()}"))
    claim = await stale_service.claim_next("worker-1")
    assert claim is not None

    with pytest.raises(JobLeaseLostError):
        await stale_service.execute(claim)

    async with session_factory() as session:
        versions = (
            (
                await session.execute(
                    select(ArticleVersion).where(ArticleVersion.generation_job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
    assert versions == []
    assert stale_service.active_renewal_task_count == 0


async def test_second_worker_takeover_fences_original_worker(
    generation_environment,
) -> None:
    service, session_factory, storage, account_id, _ = generation_environment
    release = asyncio.Event()
    started = asyncio.Event()
    blocking_provider = DelayedFakeProvider(
        FakeModelProvider(
            default_text_response="# 接管测试\n\n第二个 Worker 的正文。",
            structured_responses=[_outline_response(), _metadata_response()],
        ),
        delay_seconds=0,
        release=release,
        started=started,
    )
    first_service = _service(
        session_factory,
        storage,
        clock=lambda: datetime.now(UTC),
        provider=blocking_provider,
        service_cls=NoHeartbeatService,
        job_type=service.job_type,
        lease_seconds=0.12,
        renewal_interval_seconds=0.02,
    )
    second_service = _service(
        session_factory,
        storage,
        clock=lambda: datetime.now(UTC),
        job_type=service.job_type,
        lease_seconds=2,
        renewal_interval_seconds=0.2,
    )
    job = await first_service.create_job(_request(account_id, key=f"takeover-{uuid4()}"))
    first_claim = await first_service.claim_next("worker-1")
    assert first_claim is not None
    first_execution = asyncio.create_task(first_service.execute(first_claim))
    await asyncio.wait_for(started.wait(), timeout=2)

    await asyncio.sleep(0.15)
    second_claim = await second_service.claim_next("worker-2")
    assert second_claim is not None
    second_result = await second_service.execute(second_claim)
    release.set()
    with pytest.raises(JobLeaseLostError):
        await first_execution

    async with session_factory() as session:
        versions = (
            (
                await session.execute(
                    select(ArticleVersion).where(ArticleVersion.generation_job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
        article = await session.get(Article, job.article_id)
    assert len(versions) == 1
    assert versions[0].id == second_result.version_id
    assert article is not None
    assert article.current_version_id == second_result.version_id


async def test_version_transaction_failure_cleans_generated_assets(
    generation_environment,
) -> None:
    service, session_factory, storage, account_id, clock = generation_environment
    failing_service = _service(
        session_factory,
        storage,
        clock=clock,
        service_cls=FailingVersionService,
        job_type=service.job_type,
    )
    job = await failing_service.create_job(_request(account_id, key=f"version-fail-{uuid4()}"))
    claim = await failing_service.claim_next("worker-1")
    assert claim is not None

    with pytest.raises(RuntimeError, match="版本事务失败"):
        await failing_service.execute(claim)

    async with session_factory() as session:
        files = (
            (
                await session.execute(
                    select(StoredFile).where(StoredFile.generation_job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
        versions = (
            (
                await session.execute(
                    select(ArticleVersion).where(ArticleVersion.generation_job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
    assert files == []
    assert versions == []


async def test_lease_loss_before_persist_cleans_generated_assets(
    generation_environment,
) -> None:
    service, session_factory, storage, account_id, clock = generation_environment
    lease_lost_service = _service(
        session_factory,
        storage,
        clock=clock,
        service_cls=LeaseLostPersistService,
        job_type=service.job_type,
    )
    job = await lease_lost_service.create_job(_request(account_id, key=f"lease-cleanup-{uuid4()}"))
    claim = await lease_lost_service.claim_next("worker-1")
    assert claim is not None

    with pytest.raises(JobLeaseLostError):
        await lease_lost_service.execute(claim)

    async with session_factory() as session:
        files = (
            (
                await session.execute(
                    select(StoredFile).where(StoredFile.generation_job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
    assert files == []


async def test_interrupted_generation_assets_are_identifiable_and_cleanup_is_idempotent(
    generation_environment,
) -> None:
    service, session_factory, _, account_id, _ = generation_environment
    job = await service.create_job(_request(account_id, key=f"interrupted-{uuid4()}"))
    claim = await service.claim_next("worker-1")
    assert claim is not None
    image_response = await service._provider.generate_image(
        ImageGenerationRequest(prompt="中断测试封面", size="64x64")
    )
    await service._image_service.ingest_generated(
        content=image_response.output.content,
        original_name="interrupted-cover.png",
        declared_mime_type=image_response.output.mime_type,
        generation_job_id=job.id,
        generation_attempt=claim.attempt_count,
        generation_role_prefix="cover",
    )

    async with session_factory() as session:
        files = (
            (
                await session.execute(
                    select(StoredFile).where(StoredFile.generation_job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(files) == 2

    first = await service.cleanup_generation_files(
        job.id,
        generation_attempt=claim.attempt_count,
    )
    second = await service.cleanup_generation_files(
        job.id,
        generation_attempt=claim.attempt_count,
    )
    assert len(first.deleted_file_ids) == 2
    assert second.deleted_file_ids == ()


async def test_generated_cleanup_preserves_shared_content_object(
    generation_environment,
) -> None:
    service, _, _, account_id, _ = generation_environment
    job = await service.create_job(_request(account_id, key=f"shared-{uuid4()}"))
    claim = await service.claim_next("worker-1")
    assert claim is not None
    image_response = await service._provider.generate_image(
        ImageGenerationRequest(prompt="共享对象测试", size="64x64")
    )
    generated = await service._image_service.ingest_generated(
        content=image_response.output.content,
        original_name="shared-cover.png",
        declared_mime_type=image_response.output.mime_type,
        generation_job_id=job.id,
        generation_attempt=claim.attempt_count,
        generation_role_prefix="cover",
    )
    shared = await service._file_service.upload(
        content=image_response.output.content,
        original_name="shared-normal.png",
        declared_mime_type=image_response.output.mime_type,
    )
    assert shared.content_object_id == generated.original.content_object_id

    cleanup = await service.cleanup_generation_files(
        job.id,
        generation_attempt=claim.attempt_count,
    )
    fetched, content = await service._file_service.read(shared.id)

    assert len(cleanup.deleted_file_ids) == 2
    assert fetched.id == shared.id
    assert content == image_response.output.content
