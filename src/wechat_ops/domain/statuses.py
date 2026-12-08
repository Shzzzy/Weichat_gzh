from enum import StrEnum


class ProductionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    GENERATED = "generated"
    FAILED = "failed"
    NEEDS_ATTENTION = "needs_attention"
    TERMINATED = "terminated"


class AuditStatus(StrEnum):
    NOT_SUBMITTED = "not_submitted"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    RETURNED = "returned"
    REJECTED = "rejected"


class PublicationStatus(StrEnum):
    NOT_ENTERED = "not_entered"
    SCHEDULED = "scheduled"
    PUBLISHING = "publishing"
    MANUAL_HANDOFF_PENDING = "manual_handoff_pending"
    MANUAL_CONFIRMATION_PENDING = "manual_confirmation_pending"
    PUBLISHED = "published"
    FAILED = "failed"
    UNKNOWN = "unknown"


class InvalidStateTransition(ValueError):
    def __init__(
        self,
        dimension: str,
        current: StrEnum,
        target: StrEnum,
    ) -> None:
        self.dimension = dimension
        self.current = current
        self.target = target
        super().__init__(
            f"非法 {dimension} 转换: {current.value} -> {target.value}"
        )


PRODUCTION_TRANSITIONS: dict[ProductionStatus, frozenset[ProductionStatus]] = {
    ProductionStatus.PENDING: frozenset(
        {ProductionStatus.RUNNING, ProductionStatus.TERMINATED}
    ),
    ProductionStatus.RUNNING: frozenset(
        {
            ProductionStatus.GENERATED,
            ProductionStatus.FAILED,
            ProductionStatus.NEEDS_ATTENTION,
            ProductionStatus.TERMINATED,
        }
    ),
    ProductionStatus.GENERATED: frozenset(),
    ProductionStatus.FAILED: frozenset(
        {ProductionStatus.RUNNING, ProductionStatus.NEEDS_ATTENTION}
    ),
    ProductionStatus.NEEDS_ATTENTION: frozenset(
        {ProductionStatus.RUNNING, ProductionStatus.TERMINATED}
    ),
    ProductionStatus.TERMINATED: frozenset(),
}

AUDIT_TRANSITIONS: dict[AuditStatus, frozenset[AuditStatus]] = {
    AuditStatus.NOT_SUBMITTED: frozenset({AuditStatus.PENDING_REVIEW}),
    AuditStatus.PENDING_REVIEW: frozenset(
        {AuditStatus.APPROVED, AuditStatus.RETURNED, AuditStatus.REJECTED}
    ),
    AuditStatus.APPROVED: frozenset(),
    AuditStatus.RETURNED: frozenset(),
    AuditStatus.REJECTED: frozenset(),
}

PUBLICATION_TRANSITIONS: dict[
    PublicationStatus, frozenset[PublicationStatus]
] = {
    PublicationStatus.NOT_ENTERED: frozenset(
        {
            PublicationStatus.SCHEDULED,
            PublicationStatus.MANUAL_HANDOFF_PENDING,
        }
    ),
    PublicationStatus.SCHEDULED: frozenset(
        {
            PublicationStatus.PUBLISHING,
            PublicationStatus.MANUAL_HANDOFF_PENDING,
            PublicationStatus.NOT_ENTERED,
        }
    ),
    PublicationStatus.PUBLISHING: frozenset(
        {
            PublicationStatus.PUBLISHED,
            PublicationStatus.FAILED,
            PublicationStatus.UNKNOWN,
        }
    ),
    PublicationStatus.MANUAL_HANDOFF_PENDING: frozenset(
        {
            PublicationStatus.MANUAL_CONFIRMATION_PENDING,
            PublicationStatus.NOT_ENTERED,
        }
    ),
    PublicationStatus.MANUAL_CONFIRMATION_PENDING: frozenset(
        {
            PublicationStatus.PUBLISHED,
            PublicationStatus.UNKNOWN,
            PublicationStatus.MANUAL_HANDOFF_PENDING,
        }
    ),
    PublicationStatus.PUBLISHED: frozenset(),
    PublicationStatus.FAILED: frozenset(
        {
            PublicationStatus.SCHEDULED,
            PublicationStatus.MANUAL_HANDOFF_PENDING,
            PublicationStatus.UNKNOWN,
            PublicationStatus.NOT_ENTERED,
        }
    ),
    PublicationStatus.UNKNOWN: frozenset(
        {
            PublicationStatus.PUBLISHED,
            PublicationStatus.FAILED,
            PublicationStatus.MANUAL_CONFIRMATION_PENDING,
        }
    ),
}


def _validate_transition[StatusT: StrEnum](
    dimension: str,
    current: StatusT,
    target: StatusT,
    transitions: dict[StatusT, frozenset[StatusT]],
) -> StatusT:
    if target not in transitions[current]:
        raise InvalidStateTransition(dimension, current, target)
    return target


def validate_production_transition(
    current: ProductionStatus,
    target: ProductionStatus,
) -> ProductionStatus:
    return _validate_transition(
        "production_status",
        current,
        target,
        PRODUCTION_TRANSITIONS,
    )


def validate_audit_transition(
    current: AuditStatus,
    target: AuditStatus,
) -> AuditStatus:
    return _validate_transition(
        "audit_status",
        current,
        target,
        AUDIT_TRANSITIONS,
    )


def validate_publication_transition(
    current: PublicationStatus,
    target: PublicationStatus,
) -> PublicationStatus:
    return _validate_transition(
        "publication_status",
        current,
        target,
        PUBLICATION_TRANSITIONS,
    )

