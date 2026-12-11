from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wechat_ops.api.auth import ReviewerIdentity
from wechat_ops.domain.statuses import AuditStatus
from wechat_ops.models.article import Article, ArticleVersion
from wechat_ops.models.audit import AuditEvent
from wechat_ops.models.quality import (
    QualityFinding,
    QualityReport,
    QualityReportStatus,
    QualitySeverity,
)
from wechat_ops.models.review import Review, ReviewDecision
from wechat_ops.review.schemas import ReviewDecisionRequest


class ReviewResourceNotFoundError(LookupError):
    """文章、版本或 QA 报告不存在或归属不匹配。"""


class ReviewConflictError(RuntimeError):
    """当前版本或审核状态与请求冲突。"""


class ReviewValidationError(ValueError):
    """审核请求参数与 QA 结果不匹配。"""


@dataclass(frozen=True, slots=True)
class ReviewSubmissionResult:
    review: Review
    audit_status: AuditStatus
    created: bool


@dataclass(frozen=True, slots=True)
class ReviewHistoryResult:
    article: Article
    version: ArticleVersion
    reviews: tuple[Review, ...]


class ReviewService:
    """在单一事务中完成人工审核记录和版本审核状态转换。"""

    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def submit_review(
        self,
        article_id: UUID,
        version_id: UUID,
        *,
        reviewer: ReviewerIdentity,
        request: ReviewDecisionRequest,
    ) -> ReviewSubmissionResult:
        acknowledged = tuple(str(item) for item in request.acknowledged_finding_ids)
        async with self._session_factory() as session:
            async with session.begin():
                article = (
                    await session.execute(
                        select(Article)
                        .where(Article.id == article_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if article is None:
                    raise ReviewResourceNotFoundError("文章不存在")
                version = (
                    await session.execute(
                        select(ArticleVersion)
                        .where(
                            ArticleVersion.id == version_id,
                            ArticleVersion.article_id == article_id,
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if version is None:
                    raise ReviewResourceNotFoundError("文章版本不存在")
                if article.current_version_id != version.id:
                    raise ReviewConflictError("只能审核文章当前版本")

                requested_report = (
                    await session.execute(
                        select(QualityReport).where(
                            QualityReport.id == request.quality_report_id,
                            QualityReport.article_id == article_id,
                            QualityReport.article_version_id == version.id,
                        )
                    )
                ).scalar_one_or_none()
                if requested_report is None:
                    raise ReviewResourceNotFoundError("QA 报告不存在或归属不匹配")
                if requested_report.snapshot_hash != version.snapshot_hash:
                    raise ReviewConflictError("QA 报告 snapshot_hash 与版本不一致")

                latest_report = (
                    await session.execute(
                        select(QualityReport)
                        .where(
                            QualityReport.article_id == article_id,
                            QualityReport.article_version_id == version.id,
                            QualityReport.snapshot_hash == version.snapshot_hash,
                        )
                        .order_by(QualityReport.run_no.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if latest_report is None:
                    raise ReviewConflictError("当前版本没有有效 QA 报告")
                if latest_report.id != requested_report.id:
                    raise ReviewConflictError("只能审核当前版本的最新 QA 报告")

                existing_review = (
                    await session.execute(
                        select(Review)
                        .where(
                            Review.article_id == article_id,
                            Review.article_version_id == version.id,
                            Review.snapshot_hash == version.snapshot_hash,
                        )
                        .order_by(Review.created_at.desc(), Review.id.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing_review is not None:
                    if self._is_same_review(
                        existing_review,
                        reviewer=reviewer,
                        request=request,
                        acknowledged=acknowledged,
                    ):
                        return ReviewSubmissionResult(
                            review=existing_review,
                            audit_status=version.audit_status,
                            created=False,
                        )
                    raise ReviewConflictError("当前版本已经完成审核")
                if version.audit_status in {
                    AuditStatus.APPROVED,
                    AuditStatus.RETURNED,
                    AuditStatus.REJECTED,
                }:
                    raise ReviewConflictError("当前版本审核状态不允许再次审核")

                await self._validate_decision_request(
                    session,
                    version=version,
                    report=latest_report,
                    request=request,
                    acknowledged=acknowledged,
                )

                review = Review(
                    article_id=article_id,
                    article_version_id=version.id,
                    snapshot_hash=version.snapshot_hash,
                    quality_report_id=latest_report.id,
                    decision=request.decision,
                    reviewer=reviewer.identity,
                    reason=request.reason,
                    acknowledged_finding_ids=list(acknowledged),
                )
                session.add(review)
                await session.flush()

                target_audit_status = await self._apply_audit_status(
                    session,
                    version,
                    request.decision,
                )
                await session.refresh(review)
                session.add(
                    AuditEvent(
                        actor=reviewer.identity,
                        entity_type="article_version",
                        entity_id=version.id,
                        action=f"review.{request.decision.value}",
                        details={
                            "review_id": str(review.id),
                            "article_id": str(article_id),
                            "quality_report_id": str(latest_report.id),
                            "snapshot_hash": version.snapshot_hash,
                            "acknowledged_finding_ids": list(acknowledged),
                        },
                    )
                )
                return ReviewSubmissionResult(
                    review=review,
                    audit_status=target_audit_status,
                    created=True,
                )

    async def list_reviews(
        self,
        article_id: UUID,
        version_id: UUID,
    ) -> ReviewHistoryResult:
        async with self._session_factory() as session:
            article = await session.get(Article, article_id)
            if article is None:
                raise ReviewResourceNotFoundError("文章不存在")
            version = (
                await session.execute(
                    select(ArticleVersion).where(
                        ArticleVersion.id == version_id,
                        ArticleVersion.article_id == article_id,
                    )
                )
            ).scalar_one_or_none()
            if version is None:
                raise ReviewResourceNotFoundError("文章版本不存在")
            reviews = tuple(
                (
                    await session.execute(
                        select(Review)
                        .where(
                            Review.article_id == article_id,
                            Review.article_version_id == version_id,
                        )
                        .order_by(Review.created_at.desc(), Review.id.desc())
                    )
                )
                .scalars()
                .all()
            )
            return ReviewHistoryResult(
                article=article,
                version=version,
                reviews=reviews,
            )

    @staticmethod
    async def _apply_audit_status(
        session: AsyncSession,
        version: ArticleVersion,
        decision: ReviewDecision,
    ) -> AuditStatus:
        if version.audit_status is AuditStatus.NOT_SUBMITTED:
            version.audit_status = AuditStatus.PENDING_REVIEW
            await session.flush()
        target_audit_status = ReviewService._audit_status_for_decision(decision)
        version.audit_status = target_audit_status
        await session.flush()
        return target_audit_status

    @staticmethod
    async def _validate_decision_request(
        session: AsyncSession,
        *,
        version: ArticleVersion,
        report: QualityReport,
        request: ReviewDecisionRequest,
        acknowledged: tuple[str, ...],
    ) -> None:
        acknowledged_set = set(acknowledged)
        if len(acknowledged_set) != len(acknowledged):
            raise ReviewValidationError("确认 Finding 列表不能包含重复 ID")
        if request.decision is ReviewDecision.APPROVED:
            if report.status not in {
                QualityReportStatus.PASSED,
                QualityReportStatus.CONDITIONAL,
            }:
                raise ReviewConflictError(
                    "只有 passed 或 conditional QA 报告允许审核通过"
                )
            warning_ids = set(
                (
                    await session.execute(
                        select(QualityFinding.id).where(
                            QualityFinding.quality_report_id == report.id,
                            QualityFinding.severity == QualitySeverity.WARNING,
                        )
                    )
                )
                .scalars()
                .all()
            )
            warning_id_strings = {str(item) for item in warning_ids}
            if report.status is QualityReportStatus.CONDITIONAL:
                if acknowledged_set != warning_id_strings:
                    raise ReviewValidationError(
                        "conditional 审核必须完整确认全部 WARNING Finding"
                    )
            elif acknowledged_set:
                raise ReviewValidationError("passed 报告不需要确认 Finding")
        else:
            if not request.reason.strip():
                raise ReviewValidationError("退回或拒绝必须填写审核意见")
            if acknowledged_set:
                raise ReviewValidationError("退回或拒绝不能提交 Finding 确认列表")

        if report.snapshot_hash != version.snapshot_hash:
            raise ReviewConflictError("QA 报告 snapshot_hash 与版本不一致")

    @staticmethod
    def _is_same_review(
        review: Review,
        *,
        reviewer: ReviewerIdentity,
        request: ReviewDecisionRequest,
        acknowledged: tuple[str, ...],
    ) -> bool:
        return (
            review.decision is request.decision
            and review.quality_report_id == request.quality_report_id
            and review.reviewer == reviewer.identity
            and review.reason == request.reason
            and set(review.acknowledged_finding_ids) == set(acknowledged)
        )

    @staticmethod
    def _audit_status_for_decision(decision: ReviewDecision) -> AuditStatus:
        if decision is ReviewDecision.APPROVED:
            return AuditStatus.APPROVED
        if decision is ReviewDecision.RETURNED:
            return AuditStatus.RETURNED
        return AuditStatus.REJECTED
