from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wechat_ops.domain.statuses import AuditStatus, ProductionStatus, PublicationStatus
from wechat_ops.domain.versioning import (
    ArticleSnapshot,
    compute_render_hash,
    compute_snapshot_hash,
)
from wechat_ops.generation.schemas import (
    ArticleMetadata,
    ArticleOutline,
    GenerationJobRequest,
)
from wechat_ops.media.image_processor import ImageProcessingError
from wechat_ops.media.image_service import ImageIngestionResult, ImageIngestionService
from wechat_ops.model_providers.base import (
    ImageGenerationRequest,
    ModelProvider,
    ModelProviderError,
    StructuredGenerationRequest,
    TextGenerationRequest,
)
from wechat_ops.models.account import AccountProfile
from wechat_ops.models.article import (
    Article,
    ArticleAsset,
    ArticleBrief,
    ArticleVersion,
    AssetSourceType,
    AssetType,
)
from wechat_ops.models.job import Job, JobEvent, JobStatus
from wechat_ops.storage.service import GenerationFileCleanupResult, StoredFileService


class GenerationJobConflictError(RuntimeError):
    """相同幂等键对应了不同的生成请求。"""


class JobLeaseLostError(RuntimeError):
    """任务租约已失效，当前 Worker 不得再写入结果。"""


class _LeaseRenewalGuard:
    def __init__(
        self,
        *,
        owner: ArticleGenerationService,
        claim: ClaimedGenerationJob,
        interval_seconds: float,
    ) -> None:
        self._owner = owner
        self._claim = claim
        self._interval_seconds = interval_seconds
        self._stop_event = asyncio.Event()
        self._lost_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._error: Exception | None = None
        self.renewed_until = claim.lease_expires_at

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())
        self._owner._register_renewal_task(self._task)

    def ensure_valid(self) -> None:
        if self._error is not None:
            raise JobLeaseLostError("任务续租失败") from self._error
        if self._lost_event.is_set():
            raise JobLeaseLostError("任务租约已被其他 Worker 接管")
        if self._owner._now() >= self.renewed_until:
            raise JobLeaseLostError("任务租约已过期")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            try:
                await self._task
            finally:
                self._owner._unregister_renewal_task(self._task)
                self._task = None

    async def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self._interval_seconds,
                    )
                except TimeoutError:
                    pass
                else:
                    return

                try:
                    renewed = await self._owner._renew_lease(self._claim)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._error = exc
                    self._lost_event.set()
                    return
                if not renewed:
                    self._lost_event.set()
                    return
                self.renewed_until = self._owner._now() + timedelta(
                    seconds=self._owner.lease_seconds
                )
        finally:
            self._stop_event.set()


@dataclass(frozen=True, slots=True)
class ClaimedGenerationJob:
    job_id: UUID
    article_id: UUID
    worker_id: str
    lease_token: str
    attempt_count: int
    lease_expires_at: datetime


@dataclass(frozen=True, slots=True)
class GenerationExecutionResult:
    job_id: UUID
    article_id: UUID
    status: JobStatus
    version_id: UUID | None
    created_new_version: bool


@dataclass(frozen=True, slots=True)
class _ExecutionContext:
    job: Job
    brief: ArticleBrief
    article: Article
    account: AccountProfile


@dataclass(frozen=True, slots=True)
class _GeneratedContent:
    outline: ArticleOutline
    metadata: ArticleMetadata
    markdown_body: str
    image: ImageIngestionResult
    text_models: tuple[str, ...]
    image_model: str
    usage: dict[str, object]
    image_cost_amount: Decimal
    image_cost_currency: str


class ArticleGenerationService:
    """数据库扫描队列和文章版本持久化；数据库记录始终是任务事实来源。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        provider: ModelProvider,
        image_service: ImageIngestionService,
        file_service: StoredFileService,
        job_type: str = "article_generation",
        lease_seconds: float = 300,
        retry_base_seconds: float = 10,
        renewal_interval_seconds: float | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not job_type:
            raise ValueError("job_type 不能为空")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds 必须大于零")
        if retry_base_seconds <= 0:
            raise ValueError("retry_base_seconds 必须大于零")
        renewal_interval = renewal_interval_seconds or lease_seconds / 3
        if renewal_interval <= 0 or renewal_interval >= lease_seconds:
            raise ValueError("renewal_interval_seconds 必须大于零且小于 lease_seconds")
        self._session_factory = session_factory
        self._provider = provider
        self._image_service = image_service
        self._file_service = file_service
        self._job_type = job_type
        self._lease_seconds = lease_seconds
        self._retry_base_seconds = retry_base_seconds
        self._renewal_interval_seconds = renewal_interval
        self._clock = clock or (lambda: datetime.now(UTC))
        self._active_renewal_tasks: set[asyncio.Task[None]] = set()

    @property
    def job_type(self) -> str:
        return self._job_type

    @property
    def lease_seconds(self) -> float:
        return self._lease_seconds

    @property
    def active_renewal_task_count(self) -> int:
        return len(self._active_renewal_tasks)

    async def create_job(self, request: GenerationJobRequest) -> Job:
        self._validate_request(request)
        request_fingerprint = self._request_fingerprint(request)
        lock_key = f"{self._job_type}:{request.idempotency_key}"

        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                    {"lock_key": lock_key},
                )
                existing = (
                    await session.execute(
                        select(Job).where(
                            Job.job_type == self._job_type,
                            Job.idempotency_key == request.idempotency_key,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    self._assert_same_request(existing, request_fingerprint)
                    return existing

                account = await session.get(AccountProfile, request.account_id)
                if account is None:
                    raise LookupError(f"账号不存在: {request.account_id}")

                article = await self._get_or_create_article(session, request)
                brief = ArticleBrief(
                    article_id=article.id,
                    topic=request.topic,
                    reader_problem=request.reader_problem,
                    instructions=request.instructions,
                    input_snapshot=request.input_snapshot,
                )
                session.add(brief)
                await session.flush()

                job = Job(
                    job_type=self._job_type,
                    status=JobStatus.QUEUED,
                    idempotency_key=request.idempotency_key,
                    article_id=article.id,
                    payload={
                        "brief_id": str(brief.id),
                        "parent_version_id": (
                            str(article.current_version_id)
                            if article.current_version_id is not None
                            else None
                        ),
                        "disclosure": request.disclosure,
                        "request_fingerprint": request_fingerprint,
                    },
                    max_attempts=request.max_attempts,
                )
                session.add(job)
                await session.flush()
                session.add(
                    JobEvent(
                        job_id=job.id,
                        event_type="created",
                        to_status=JobStatus.QUEUED,
                        details={"idempotency_key": request.idempotency_key},
                    )
                )
                return job

    async def claim_next(self, worker_id: str) -> ClaimedGenerationJob | None:
        if not worker_id:
            raise ValueError("worker_id 不能为空")
        claimed_at = self._now()
        await self.recover_expired_leases()

        async with self._session_factory() as session:
            async with session.begin():
                job = (
                    await session.execute(
                        select(Job)
                        .where(
                            Job.job_type == self._job_type,
                            Job.attempt_count < Job.max_attempts,
                            or_(
                                Job.status == JobStatus.QUEUED,
                                Job.status == JobStatus.FAILED_RETRYABLE,
                            ),
                            or_(
                                Job.next_run_at.is_(None),
                                Job.next_run_at <= claimed_at,
                            ),
                        )
                        .order_by(Job.created_at, Job.id)
                        .with_for_update(skip_locked=True)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if job is None:
                    return None

                from_status = job.status
                lease_token = uuid4().hex
                lease_expires_at = claimed_at + timedelta(seconds=self._lease_seconds)
                job.status = JobStatus.RUNNING
                job.attempt_count += 1
                job.locked_by = worker_id
                job.locked_at = claimed_at
                job.lease_expires_at = lease_expires_at
                job.lease_token = lease_token
                job.heartbeat_at = claimed_at
                job.next_run_at = None
                session.add(
                    JobEvent(
                        job_id=job.id,
                        event_type="claimed",
                        from_status=from_status,
                        to_status=JobStatus.RUNNING,
                        details={
                            "worker_id": worker_id,
                            "attempt_count": job.attempt_count,
                        },
                    )
                )
                await session.flush()
                if job.article_id is None:
                    raise RuntimeError("文章生成任务缺少 article_id")
                return ClaimedGenerationJob(
                    job_id=job.id,
                    article_id=job.article_id,
                    worker_id=worker_id,
                    lease_token=lease_token,
                    attempt_count=job.attempt_count,
                    lease_expires_at=lease_expires_at,
                )

    async def heartbeat(
        self,
        claim: ClaimedGenerationJob,
        *,
        lease_seconds: float | None = None,
    ) -> bool:
        heartbeat_at = self._now()
        duration = lease_seconds or self._lease_seconds
        if duration <= 0:
            raise ValueError("lease_seconds 必须大于零")
        async with self._session_factory() as session:
            async with session.begin():
                job = (
                    await session.execute(
                        select(Job).where(Job.id == claim.job_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if (
                    job is None
                    or job.status is not JobStatus.RUNNING
                    or job.locked_by != claim.worker_id
                    or job.lease_token != claim.lease_token
                    or job.lease_expires_at is None
                    or job.lease_expires_at <= heartbeat_at
                ):
                    return False
                job.heartbeat_at = heartbeat_at
                job.lease_expires_at = heartbeat_at + timedelta(seconds=duration)
                return True

    async def recover_expired_leases(self) -> int:
        recovered_at = self._now()
        async with self._session_factory() as session:
            async with session.begin():
                jobs = (
                    (
                        await session.execute(
                            select(Job)
                            .where(
                                Job.job_type == self._job_type,
                                Job.status == JobStatus.RUNNING,
                                Job.lease_expires_at.is_not(None),
                                Job.lease_expires_at < recovered_at,
                            )
                            .with_for_update(skip_locked=True)
                        )
                    )
                    .scalars()
                    .all()
                )
                for job in jobs:
                    from_status = job.status
                    if job.attempt_count >= job.max_attempts:
                        job.status = JobStatus.FAILED_TERMINAL
                        job.last_error = "任务租约过期且已达到最大尝试次数"
                        event_type = "lease_expired_terminal"
                    else:
                        job.status = JobStatus.QUEUED
                        job.next_run_at = recovered_at
                        job.last_error = "任务租约过期，已重新入队"
                        event_type = "lease_expired_requeued"
                    job.locked_by = None
                    job.locked_at = None
                    job.lease_expires_at = None
                    job.lease_token = None
                    job.heartbeat_at = None
                    session.add(
                        JobEvent(
                            job_id=job.id,
                            event_type=event_type,
                            from_status=from_status,
                            to_status=job.status,
                            details={"attempt_count": job.attempt_count},
                        )
                    )
                return len(jobs)

    async def execute(self, claim: ClaimedGenerationJob) -> GenerationExecutionResult:
        renewal = _LeaseRenewalGuard(
            owner=self,
            claim=claim,
            interval_seconds=self._renewal_interval_seconds,
        )
        renewal.start()
        try:
            context = await self._execution_context(claim)
            if context.job.status is JobStatus.SUCCEEDED and context.job.article_version_id:
                return GenerationExecutionResult(
                    job_id=context.job.id,
                    article_id=context.article.id,
                    status=JobStatus.SUCCEEDED,
                    version_id=context.job.article_version_id,
                    created_new_version=False,
                )

            try:
                generated = await self._generate_content(context, claim=claim)
            except Exception as exc:
                renewal.ensure_valid()
                retryable = not isinstance(exc, ModelProviderError) or exc.retryable
                if isinstance(exc, ImageProcessingError):
                    retryable = True
                retry_after = (
                    exc.retry_after_seconds if isinstance(exc, ModelProviderError) else None
                )
                result = await self._schedule_failure(
                    claim,
                    exc,
                    retryable=retryable,
                    retry_after_seconds=retry_after,
                )
                await self._cleanup_attempt(claim)
                return result

            renewal.ensure_valid()
            return await self._persist_generated_version(
                claim,
                context,
                generated,
            )
        except Exception:
            await self._cleanup_attempt(claim)
            raise
        finally:
            await renewal.stop()

    async def cleanup_generation_files(
        self,
        generation_job_id: UUID,
        *,
        generation_attempt: int | None = None,
    ) -> GenerationFileCleanupResult:
        return await self._file_service.cleanup_generation_files(
            generation_job_id,
            generation_attempt=generation_attempt,
        )

    async def execute_next(self, worker_id: str) -> GenerationExecutionResult | None:
        claim = await self.claim_next(worker_id)
        if claim is None:
            return None
        return await self.execute(claim)

    async def _cleanup_attempt(self, claim: ClaimedGenerationJob) -> None:
        try:
            await self.cleanup_generation_files(
                claim.job_id,
                generation_attempt=claim.attempt_count,
            )
        except Exception:
            # 文件记录已带生成任务标识，清理失败时保留为可恢复的待清理资产。
            return

    async def _generate_content(
        self,
        context: _ExecutionContext,
        *,
        claim: ClaimedGenerationJob,
    ) -> _GeneratedContent:
        outline_response = await self._provider.generate_structured(
            StructuredGenerationRequest(
                prompt=(
                    f"为公众号文章生成大纲。\n选题：{context.brief.topic}\n"
                    f"读者问题：{context.brief.reader_problem}\n"
                    f"补充要求：{context.brief.instructions}"
                ),
                system_prompt=(
                    "你是宠物行为科普编辑。大纲必须可验证、不过度拟人化。"
                    f"账号风格：{context.account.style_guide}"
                ),
                schema_name="article_outline",
                json_schema=ArticleOutline.model_json_schema(),
            ),
            ArticleOutline,
        )
        body_response = await self._provider.generate_text(
            TextGenerationRequest(
                prompt=(
                    "根据以下大纲撰写 Markdown 正文，不编造来源。\n"
                    f"选题：{context.brief.topic}\n"
                    f"读者问题：{context.brief.reader_problem}\n"
                    f"大纲：{outline_response.output.model_dump_json()}"
                ),
                system_prompt=(
                    "你是宠物行为科普作者。内容准确、克制、结构清晰。"
                    f"账号风格：{context.account.style_guide}"
                ),
            )
        )
        if not body_response.output.strip():
            raise ValueError("模型返回了空正文")

        metadata_response = await self._provider.generate_structured(
            StructuredGenerationRequest(
                prompt=(f"为正文生成标题、摘要和封面提示词。\n正文：{body_response.output}"),
                system_prompt="标题必须真实表达正文内容，不使用夸张承诺。",
                schema_name="article_metadata",
                json_schema=ArticleMetadata.model_json_schema(),
            ),
            ArticleMetadata,
        )
        image_response = await self._provider.generate_image(
            ImageGenerationRequest(
                prompt=metadata_response.output.cover_prompt,
                size="1024x1024",
            )
        )
        image = await self._image_service.ingest_generated(
            content=image_response.output.content,
            original_name=f"cover-{context.job.id}.png",
            declared_mime_type=image_response.output.mime_type,
            generation_job_id=context.job.id,
            generation_attempt=claim.attempt_count,
            generation_role_prefix="cover",
        )
        return _GeneratedContent(
            outline=outline_response.output,
            metadata=metadata_response.output,
            markdown_body=body_response.output,
            image=image,
            text_models=(
                outline_response.model,
                body_response.model,
                metadata_response.model,
            ),
            image_model=image_response.model,
            usage={
                "input_tokens": sum(
                    response.usage.input_tokens
                    for response in (
                        outline_response,
                        body_response,
                        metadata_response,
                    )
                ),
                "output_tokens": sum(
                    response.usage.output_tokens
                    for response in (
                        outline_response,
                        body_response,
                        metadata_response,
                    )
                ),
                "image_units": image_response.usage.image_units,
            },
            image_cost_amount=image_response.cost.amount,
            image_cost_currency=image_response.cost.currency,
        )

    async def _persist_generated_version(
        self,
        claim: ClaimedGenerationJob,
        context: _ExecutionContext,
        generated: _GeneratedContent,
    ) -> GenerationExecutionResult:
        async with self._session_factory() as session:
            async with session.begin():
                job = (
                    await session.execute(
                        select(Job).where(Job.id == claim.job_id).with_for_update()
                    )
                ).scalar_one()
                if job.status is JobStatus.SUCCEEDED and job.article_version_id:
                    return GenerationExecutionResult(
                        job_id=job.id,
                        article_id=context.article.id,
                        status=JobStatus.SUCCEEDED,
                        version_id=job.article_version_id,
                        created_new_version=False,
                    )
                self._assert_lease(job, claim, self._now())

                article = (
                    await session.execute(
                        select(Article).where(Article.id == context.article.id).with_for_update()
                    )
                ).scalar_one()
                existing = (
                    await session.execute(
                        select(ArticleVersion).where(ArticleVersion.generation_job_id == job.id)
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    job.article_version_id = existing.id
                    job.status = JobStatus.SUCCEEDED
                    self._clear_lease(job)
                    return GenerationExecutionResult(
                        job_id=job.id,
                        article_id=article.id,
                        status=JobStatus.SUCCEEDED,
                        version_id=existing.id,
                        created_new_version=False,
                    )

                next_version_no = await session.scalar(
                    select(func.coalesce(func.max(ArticleVersion.version_no), 0) + 1).where(
                        ArticleVersion.article_id == article.id
                    )
                )
                parent_version_id = self._payload_parent_version_id(job)
                disclosure = str(job.payload.get("disclosure", ""))
                image_sha256 = generated.image.processed.sha256
                snapshot = ArticleSnapshot(
                    title=generated.metadata.title,
                    summary=generated.metadata.summary,
                    markdown_body=generated.markdown_body,
                    disclosure=disclosure,
                    image_hashes=(image_sha256,),
                    source_snapshot_hashes=(),
                )
                renderer_version = "t04-unrendered"
                rendered_html = ""
                version = ArticleVersion(
                    article_id=article.id,
                    version_no=next_version_no,
                    parent_version_id=parent_version_id,
                    title=generated.metadata.title,
                    summary=generated.metadata.summary,
                    markdown_body=generated.markdown_body,
                    rendered_html=rendered_html,
                    disclosure=disclosure,
                    snapshot_hash=compute_snapshot_hash(snapshot),
                    render_hash=compute_render_hash(rendered_html, renderer_version),
                    renderer_version=renderer_version,
                    generation_job_id=job.id,
                    production_status=ProductionStatus.GENERATED,
                    audit_status=AuditStatus.NOT_SUBMITTED,
                    publication_status=PublicationStatus.NOT_ENTERED,
                    created_by=f"generation-job:{job.id}",
                )
                session.add(version)
                await session.flush()
                asset = ArticleAsset(
                    article_version_id=version.id,
                    stored_file_id=generated.image.processed.id,
                    asset_type=AssetType.COVER,
                    source_type=AssetSourceType.AI_GENERATED,
                    prompt=generated.metadata.cover_prompt,
                    license_note="AI 生成，已完成隐私元数据清理",
                    width=generated.image.processed_image.width,
                    height=generated.image.processed_image.height,
                    cost_amount=generated.image_cost_amount,
                    currency=generated.image_cost_currency,
                )
                session.add(asset)
                article.current_version_id = version.id
                job.article_version_id = version.id
                job.status = JobStatus.SUCCEEDED
                job.last_error = None
                job.next_run_at = None
                self._clear_lease(job)
                session.add(
                    JobEvent(
                        job_id=job.id,
                        event_type="succeeded",
                        from_status=JobStatus.RUNNING,
                        to_status=JobStatus.SUCCEEDED,
                        details={
                            "version_id": str(version.id),
                            "version_no": version.version_no,
                            "outline": generated.outline.model_dump(),
                            "text_models": list(generated.text_models),
                            "image_model": generated.image_model,
                            "usage": generated.usage,
                            "cover_stored_file_id": str(generated.image.processed.id),
                        },
                    )
                )
                await session.flush()
                return GenerationExecutionResult(
                    job_id=job.id,
                    article_id=article.id,
                    status=JobStatus.SUCCEEDED,
                    version_id=version.id,
                    created_new_version=True,
                )

    async def _schedule_failure(
        self,
        claim: ClaimedGenerationJob,
        error: Exception,
        *,
        retryable: bool,
        retry_after_seconds: float | None,
    ) -> GenerationExecutionResult:
        async with self._session_factory() as session:
            async with session.begin():
                job = (
                    await session.execute(
                        select(Job).where(Job.id == claim.job_id).with_for_update()
                    )
                ).scalar_one()
                if job.status is JobStatus.SUCCEEDED and job.article_version_id:
                    return GenerationExecutionResult(
                        job_id=job.id,
                        article_id=context_article_id(job),
                        status=JobStatus.SUCCEEDED,
                        version_id=job.article_version_id,
                        created_new_version=False,
                    )
                current_time = self._now()
                self._assert_lease(job, claim, current_time)
                can_retry = retryable and job.attempt_count < job.max_attempts
                next_status = JobStatus.FAILED_RETRYABLE if can_retry else JobStatus.FAILED_TERMINAL
                job.status = next_status
                error_message = f"{type(error).__name__}: {error}"
                job.last_error = error_message[:2_000]
                job.next_run_at = (
                    current_time + self._retry_delay(job.attempt_count, retry_after_seconds)
                    if can_retry
                    else None
                )
                job.article_version_id = None
                self._clear_lease(job)
                session.add(
                    JobEvent(
                        job_id=job.id,
                        event_type="retry_scheduled" if can_retry else "failed",
                        from_status=JobStatus.RUNNING,
                        to_status=next_status,
                        details={
                            "error_type": type(error).__name__,
                            "retryable": can_retry,
                            "attempt_count": job.attempt_count,
                        },
                    )
                )
                await session.flush()
                return GenerationExecutionResult(
                    job_id=job.id,
                    article_id=context_article_id(job),
                    status=next_status,
                    version_id=None,
                    created_new_version=False,
                )

    async def _execution_context(
        self,
        claim: ClaimedGenerationJob,
    ) -> _ExecutionContext:
        async with self._session_factory() as session:
            job = await session.get(Job, claim.job_id)
            if job is None:
                raise JobLeaseLostError("任务不存在")
            if job.status is JobStatus.SUCCEEDED and job.article_version_id:
                pass
            else:
                self._assert_lease(job, claim, self._now())
            brief_id = self._payload_brief_id(job)
            brief = await session.get(ArticleBrief, brief_id)
            if brief is None:
                raise RuntimeError("任务关联的文章简报不存在")
            article = await session.get(Article, brief.article_id)
            if article is None:
                raise RuntimeError("任务关联的文章不存在")
            account = await session.get(AccountProfile, article.account_id)
            if account is None:
                raise RuntimeError("文章关联的账号不存在")
            return _ExecutionContext(
                job=job,
                brief=brief,
                article=article,
                account=account,
            )

    async def _get_or_create_article(
        self,
        session: AsyncSession,
        request: GenerationJobRequest,
    ) -> Article:
        article: Article | None
        if request.article_id is None:
            article = Article(account_id=request.account_id)
            session.add(article)
            await session.flush()
            return article
        article = await session.get(
            Article,
            request.article_id,
            with_for_update=True,
        )
        if article is None:
            raise LookupError(f"文章不存在: {request.article_id}")
        if article.account_id != request.account_id:
            raise ValueError("文章不属于请求账号")
        return article

    def _assert_lease(
        self,
        job: Job,
        claim: ClaimedGenerationJob,
        now: datetime,
    ) -> None:
        if (
            job.status is not JobStatus.RUNNING
            or job.locked_by != claim.worker_id
            or job.lease_token != claim.lease_token
            or job.lease_expires_at is None
            or job.lease_expires_at <= now
        ):
            raise JobLeaseLostError("任务租约已失效")

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None:
            raise ValueError("任务时钟必须返回带时区时间")
        return value.astimezone(UTC)

    async def _renew_lease(self, claim: ClaimedGenerationJob) -> bool:
        return await self.heartbeat(claim)

    def _register_renewal_task(self, task: asyncio.Task[None]) -> None:
        self._active_renewal_tasks.add(task)

    def _unregister_renewal_task(self, task: asyncio.Task[None]) -> None:
        self._active_renewal_tasks.discard(task)

    @staticmethod
    def _clear_lease(job: Job) -> None:
        job.locked_by = None
        job.locked_at = None
        job.lease_expires_at = None
        job.lease_token = None
        job.heartbeat_at = None

    def _retry_delay(
        self,
        attempt_count: int,
        retry_after_seconds: float | None,
    ) -> timedelta:
        if retry_after_seconds is not None:
            return timedelta(seconds=max(0.0, retry_after_seconds))
        return timedelta(
            seconds=min(300, self._retry_base_seconds * (2 ** max(0, attempt_count - 1)))
        )

    def _validate_request(self, request: GenerationJobRequest) -> None:
        if not request.idempotency_key or len(request.idempotency_key) > 255:
            raise ValueError("idempotency_key 长度必须在 1 到 255 之间")
        if not request.topic.strip():
            raise ValueError("topic 不能为空")
        if request.max_attempts <= 0:
            raise ValueError("max_attempts 必须大于零")

    def _request_fingerprint(self, request: GenerationJobRequest) -> str:
        serialized = json.dumps(
            {
                "account_id": str(request.account_id),
                "article_id": (str(request.article_id) if request.article_id is not None else None),
                "topic": request.topic,
                "reader_problem": request.reader_problem,
                "instructions": request.instructions,
                "input_snapshot": request.input_snapshot,
                "disclosure": request.disclosure,
                "max_attempts": request.max_attempts,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(serialized.encode()).hexdigest()

    @staticmethod
    def _assert_same_request(job: Job, fingerprint: str) -> None:
        if job.payload.get("request_fingerprint") != fingerprint:
            raise GenerationJobConflictError("相同幂等键对应了不同的生成请求")

    @staticmethod
    def _payload_brief_id(job: Job) -> UUID:
        try:
            return UUID(str(job.payload["brief_id"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("任务 payload 缺少有效 brief_id") from exc

    @staticmethod
    def _payload_parent_version_id(job: Job) -> UUID | None:
        value = job.payload.get("parent_version_id")
        if value is None:
            return None
        try:
            return UUID(str(value))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("任务 payload 中 parent_version_id 无效") from exc


def context_article_id(job: Job) -> UUID:
    if job.article_id is None:
        raise RuntimeError("任务缺少 article_id")
    return job.article_id
