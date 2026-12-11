from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wechat_ops.domain.statuses import AuditStatus, ProductionStatus
from wechat_ops.models.article import Article, ArticleVersion
from wechat_ops.models.quality import (
    QualityFinding,
    QualityReport,
    QualityReportStatus,
    QualitySeverity,
)
from wechat_ops.models.review import Review, ReviewDecision
from wechat_ops.publication.schemas import (
    EligibilityBlocker,
    PublicationEligibilityResult,
)


class PublicationEligibilityResourceNotFoundError(LookupError):
    """文章或版本不存在。"""


class PublicationEligibilityService:
    """只读评估文章版本是否具备进入发布流程的资格。"""

    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def evaluate(
        self,
        article_id: UUID,
        version_id: UUID,
    ) -> PublicationEligibilityResult:
        async with self._session_factory() as session:
            article = await session.get(Article, article_id)
            if article is None:
                raise PublicationEligibilityResourceNotFoundError("文章不存在")
            version = (
                await session.execute(
                    select(ArticleVersion).where(
                        ArticleVersion.id == version_id,
                        ArticleVersion.article_id == article_id,
                    )
                )
            ).scalar_one_or_none()
            if version is None:
                raise PublicationEligibilityResourceNotFoundError("文章版本不存在")
            latest_report = (
                await session.execute(
                    select(QualityReport)
                    .where(
                        QualityReport.article_id == article_id,
                        QualityReport.article_version_id == version_id,
                    )
                    .order_by(QualityReport.run_no.desc(), QualityReport.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            latest_matching_report = (
                await session.execute(
                    select(QualityReport)
                    .where(
                        QualityReport.article_id == article_id,
                        QualityReport.article_version_id == version_id,
                        QualityReport.snapshot_hash == version.snapshot_hash,
                    )
                    .order_by(QualityReport.run_no.desc(), QualityReport.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            latest_review = (
                await session.execute(
                    select(Review)
                    .where(
                        Review.article_id == article_id,
                        Review.article_version_id == version_id,
                        Review.snapshot_hash == version.snapshot_hash,
                        Review.is_legacy_unbound.is_(False),
                    )
                    .order_by(Review.created_at.desc(), Review.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            warning_ids: set[str] = set()
            if (
                latest_report is not None
                and latest_report.status is QualityReportStatus.CONDITIONAL
            ):
                warning_ids = {
                    str(item)
                    for item in (
                        await session.execute(
                            select(QualityFinding.id).where(
                                QualityFinding.quality_report_id
                                == latest_report.id,
                                QualityFinding.severity
                                == QualitySeverity.WARNING,
                            )
                        )
                    )
                    .scalars()
                    .all()
                }

        blockers: list[EligibilityBlocker] = []
        is_current_version = article.current_version_id == version_id
        if not is_current_version:
            blockers.append(EligibilityBlocker.VERSION_NOT_CURRENT)
        if version.production_status is not ProductionStatus.GENERATED:
            blockers.append(EligibilityBlocker.PRODUCTION_NOT_GENERATED)

        if latest_report is None:
            blockers.append(EligibilityBlocker.QA_REPORT_MISSING)
        else:
            if (
                latest_matching_report is not None
                and latest_matching_report.id != latest_report.id
            ):
                blockers.append(EligibilityBlocker.QA_REPORT_NOT_LATEST)
            if latest_report.snapshot_hash != version.snapshot_hash:
                blockers.append(EligibilityBlocker.QA_SNAPSHOT_MISMATCH)
            if latest_report.status not in {
                QualityReportStatus.PASSED,
                QualityReportStatus.CONDITIONAL,
            }:
                blockers.append(EligibilityBlocker.QA_NOT_PASSED)

        if latest_review is None:
            blockers.append(EligibilityBlocker.REVIEW_MISSING)
        else:
            if (
                latest_review.decision is not ReviewDecision.APPROVED
                or version.audit_status is not AuditStatus.APPROVED
            ):
                blockers.append(EligibilityBlocker.REVIEW_NOT_APPROVED)
            if (
                latest_report is None
                or latest_review.quality_report_id != latest_report.id
            ):
                blockers.append(EligibilityBlocker.REVIEW_QA_MISMATCH)

        if (
            latest_report is not None
            and latest_report.status is QualityReportStatus.CONDITIONAL
            and latest_review is not None
            and latest_review.quality_report_id == latest_report.id
            and set(latest_review.acknowledged_finding_ids) != warning_ids
        ):
            blockers.append(
                EligibilityBlocker.CONDITIONAL_WARNINGS_NOT_ACKNOWLEDGED
            )

        return PublicationEligibilityResult(
            article_id=article_id,
            version_id=version_id,
            is_current_version=is_current_version,
            production_status=version.production_status,
            audit_status=version.audit_status,
            publication_status=version.publication_status,
            latest_quality_report_id=(
                latest_report.id if latest_report is not None else None
            ),
            latest_quality_report_run_no=(
                latest_report.run_no if latest_report is not None else None
            ),
            latest_quality_report_status=(
                latest_report.status if latest_report is not None else None
            ),
            matched_review_id=(
                latest_review.id if latest_review is not None else None
            ),
            eligible=not blockers,
            blockers=tuple(blockers),
        )
