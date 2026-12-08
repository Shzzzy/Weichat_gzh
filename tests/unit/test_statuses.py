import pytest

from wechat_ops.domain.statuses import (
    AuditStatus,
    InvalidStateTransition,
    ProductionStatus,
    PublicationStatus,
    validate_audit_transition,
    validate_production_transition,
    validate_publication_transition,
)


def test_status_enum_values_are_stable() -> None:
    assert [status.value for status in ProductionStatus] == [
        "pending",
        "running",
        "generated",
        "failed",
        "needs_attention",
        "terminated",
    ]
    assert [status.value for status in AuditStatus] == [
        "not_submitted",
        "pending_review",
        "approved",
        "returned",
        "rejected",
    ]
    assert [status.value for status in PublicationStatus] == [
        "not_entered",
        "scheduled",
        "publishing",
        "manual_handoff_pending",
        "manual_confirmation_pending",
        "published",
        "failed",
        "unknown",
    ]


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ProductionStatus.PENDING, ProductionStatus.RUNNING),
        (ProductionStatus.RUNNING, ProductionStatus.GENERATED),
        (ProductionStatus.RUNNING, ProductionStatus.FAILED),
        (ProductionStatus.FAILED, ProductionStatus.RUNNING),
        (ProductionStatus.FAILED, ProductionStatus.NEEDS_ATTENTION),
        (ProductionStatus.NEEDS_ATTENTION, ProductionStatus.RUNNING),
        (ProductionStatus.NEEDS_ATTENTION, ProductionStatus.TERMINATED),
    ],
)
def test_production_transitions(
    current: ProductionStatus,
    target: ProductionStatus,
) -> None:
    assert validate_production_transition(current, target) == target


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ProductionStatus.PENDING, ProductionStatus.GENERATED),
        (ProductionStatus.GENERATED, ProductionStatus.FAILED),
        (ProductionStatus.TERMINATED, ProductionStatus.RUNNING),
    ],
)
def test_invalid_production_transitions(
    current: ProductionStatus,
    target: ProductionStatus,
) -> None:
    with pytest.raises(InvalidStateTransition, match="production_status"):
        validate_production_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (AuditStatus.NOT_SUBMITTED, AuditStatus.PENDING_REVIEW),
        (AuditStatus.PENDING_REVIEW, AuditStatus.APPROVED),
        (AuditStatus.PENDING_REVIEW, AuditStatus.RETURNED),
        (AuditStatus.PENDING_REVIEW, AuditStatus.REJECTED),
    ],
)
def test_audit_transitions(current: AuditStatus, target: AuditStatus) -> None:
    assert validate_audit_transition(current, target) == target


def test_terminal_audit_status_cannot_transition() -> None:
    with pytest.raises(InvalidStateTransition, match="audit_status"):
        validate_audit_transition(AuditStatus.APPROVED, AuditStatus.PENDING_REVIEW)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (PublicationStatus.NOT_ENTERED, PublicationStatus.SCHEDULED),
        (PublicationStatus.NOT_ENTERED, PublicationStatus.MANUAL_HANDOFF_PENDING),
        (PublicationStatus.SCHEDULED, PublicationStatus.PUBLISHING),
        (PublicationStatus.SCHEDULED, PublicationStatus.MANUAL_HANDOFF_PENDING),
        (PublicationStatus.PUBLISHING, PublicationStatus.PUBLISHED),
        (PublicationStatus.PUBLISHING, PublicationStatus.FAILED),
        (PublicationStatus.PUBLISHING, PublicationStatus.UNKNOWN),
        (
            PublicationStatus.MANUAL_HANDOFF_PENDING,
            PublicationStatus.MANUAL_CONFIRMATION_PENDING,
        ),
        (
            PublicationStatus.MANUAL_CONFIRMATION_PENDING,
            PublicationStatus.PUBLISHED,
        ),
        (PublicationStatus.FAILED, PublicationStatus.SCHEDULED),
        (PublicationStatus.UNKNOWN, PublicationStatus.PUBLISHED),
    ],
)
def test_publication_transitions(
    current: PublicationStatus,
    target: PublicationStatus,
) -> None:
    assert (
        validate_publication_transition(
            current,
            target,
            production_status=ProductionStatus.GENERATED,
            audit_status=AuditStatus.APPROVED,
        )
        == target
    )


def test_invalid_publication_transition() -> None:
    with pytest.raises(InvalidStateTransition, match="publication_status"):
        validate_publication_transition(
            PublicationStatus.NOT_ENTERED,
            PublicationStatus.PUBLISHED,
            production_status=ProductionStatus.GENERATED,
            audit_status=AuditStatus.APPROVED,
        )


@pytest.mark.parametrize("audit_status", [AuditStatus.NOT_SUBMITTED, AuditStatus.PENDING_REVIEW])
def test_gated_publication_requires_approved_audit(audit_status: AuditStatus) -> None:
    with pytest.raises(InvalidStateTransition, match="audit_status=approved"):
        validate_publication_transition(
            PublicationStatus.NOT_ENTERED,
            PublicationStatus.SCHEDULED,
            production_status=ProductionStatus.GENERATED,
            audit_status=audit_status,
        )


def test_gated_publication_requires_generated_production() -> None:
    with pytest.raises(InvalidStateTransition, match="production_status=generated"):
        validate_publication_transition(
            PublicationStatus.NOT_ENTERED,
            PublicationStatus.SCHEDULED,
            production_status=ProductionStatus.PENDING,
            audit_status=AuditStatus.APPROVED,
        )
