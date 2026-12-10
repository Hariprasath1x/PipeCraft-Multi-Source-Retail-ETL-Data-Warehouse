"""Retention policy configuration and deterministic evaluation for STR-02."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum


class LifecycleClassification(StrEnum):
    """Authoritative storage lifecycle classifications."""

    PROTECTED_ACTIVE_JOB = "PROTECTED_ACTIVE_JOB"
    PROTECTED_RETRYABLE_JOB = "PROTECTED_RETRYABLE_JOB"
    ACTIVE_REFERENCED = "ACTIVE_REFERENCED"
    COMPLETED_ARTIFACT = "COMPLETED_ARTIFACT"
    FAILED_JOB_ARTIFACT = "FAILED_JOB_ARTIFACT"
    ORPHAN_UNREFERENCED = "ORPHAN_UNREFERENCED"
    ABANDONED_UPLOAD = "ABANDONED_UPLOAD"
    DELETED_PROJECT_OR_RUN_ARTIFACT = "DELETED_PROJECT_OR_RUN_ARTIFACT"
    ABANDONED_TEMP_ARTIFACT = "ABANDONED_TEMP_ARTIFACT"
    QUARANTINED_ARTIFACT = "QUARANTINED_ARTIFACT"
    UNKNOWN_OWNERSHIP = "UNKNOWN_OWNERSHIP"


def normalize_utc(dt: datetime | None) -> datetime | None:
    """Return a timezone-aware UTC datetime, or None if missing (never fabricated)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class RetentionPolicy:
    """Validated retention thresholds for storage lifecycle candidate evaluation."""

    incomplete_upload_grace_hours: int = 1
    reserved_upload_grace_hours: int = 24
    unreferenced_grace_hours: int = 24
    temp_dir_grace_hours: int = 6
    failed_artifact_retention_days: int = 14
    completed_artifact_retention_days: int = 90
    quarantine_recovery_days: int = 7

    def __post_init__(self) -> None:
        fields = (
            ("incomplete_upload_grace_hours", self.incomplete_upload_grace_hours),
            ("reserved_upload_grace_hours", self.reserved_upload_grace_hours),
            ("unreferenced_grace_hours", self.unreferenced_grace_hours),
            ("temp_dir_grace_hours", self.temp_dir_grace_hours),
            ("failed_artifact_retention_days", self.failed_artifact_retention_days),
            ("completed_artifact_retention_days", self.completed_artifact_retention_days),
            ("quarantine_recovery_days", self.quarantine_recovery_days),
        )
        for name, value in fields:
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"RetentionPolicy.{name} must be an integer >= 1.")


@dataclass(frozen=True)
class RetentionDecision:
    """Deterministic retention eligibility outcome for a discovered candidate."""

    eligible: bool
    eligible_at: datetime | None
    reason: str


def evaluate_retention(
    classification: LifecycleClassification,
    *,
    reference_time: datetime | None,
    now: datetime,
    policy: RetentionPolicy,
    is_protected: bool,
    is_reserved_upload: bool = False,
) -> RetentionDecision:
    """Evaluate deterministic retention eligibility without relying on age alone."""
    now_utc = normalize_utc(now)
    assert now_utc is not None

    if classification == LifecycleClassification.UNKNOWN_OWNERSHIP:
        return RetentionDecision(
            eligible=False,
            eligible_at=None,
            reason="Unknown or ambiguous ownership is never eligible for retention.",
        )

    if is_protected or classification in {
        LifecycleClassification.PROTECTED_ACTIVE_JOB,
        LifecycleClassification.PROTECTED_RETRYABLE_JOB,
        LifecycleClassification.ACTIVE_REFERENCED,
    }:
        return RetentionDecision(
            eligible=False,
            eligible_at=None,
            reason=f"Protected artifact ({classification.value}) is never eligible for cleanup.",
        )

    ref_utc = normalize_utc(reference_time)
    if ref_utc is None:
        return RetentionDecision(
            eligible=False,
            eligible_at=None,
            reason="Missing reference timestamp; cannot evaluate retention without fabricating time.",
        )

    if classification == LifecycleClassification.ABANDONED_UPLOAD:
        grace_hours = (
            policy.reserved_upload_grace_hours
            if is_reserved_upload
            else policy.incomplete_upload_grace_hours
        )
        eligible_at = ref_utc + timedelta(hours=grace_hours)
        label = "reserved upload" if is_reserved_upload else "expired upload"
        return RetentionDecision(
            eligible=now_utc >= eligible_at,
            eligible_at=eligible_at,
            reason=(
                f"{label.capitalize()} past {grace_hours}h grace window."
                if now_utc >= eligible_at
                else f"{label.capitalize()} still within {grace_hours}h grace window."
            ),
        )

    if classification == LifecycleClassification.ORPHAN_UNREFERENCED:
        eligible_at = ref_utc + timedelta(hours=policy.unreferenced_grace_hours)
        return RetentionDecision(
            eligible=now_utc >= eligible_at,
            eligible_at=eligible_at,
            reason=(
                f"Unreferenced object past {policy.unreferenced_grace_hours}h grace window."
                if now_utc >= eligible_at
                else f"Unreferenced object still within {policy.unreferenced_grace_hours}h grace window."
            ),
        )

    if classification == LifecycleClassification.ABANDONED_TEMP_ARTIFACT:
        eligible_at = ref_utc + timedelta(hours=policy.temp_dir_grace_hours)
        return RetentionDecision(
            eligible=now_utc >= eligible_at,
            eligible_at=eligible_at,
            reason=(
                f"Abandoned temp directory past {policy.temp_dir_grace_hours}h grace window."
                if now_utc >= eligible_at
                else f"Abandoned temp directory still within {policy.temp_dir_grace_hours}h grace window."
            ),
        )

    if classification == LifecycleClassification.FAILED_JOB_ARTIFACT:
        eligible_at = ref_utc + timedelta(days=policy.failed_artifact_retention_days)
        return RetentionDecision(
            eligible=now_utc >= eligible_at,
            eligible_at=eligible_at,
            reason=(
                f"Failed job artifact past {policy.failed_artifact_retention_days}d retention window."
                if now_utc >= eligible_at
                else f"Failed job artifact retained within {policy.failed_artifact_retention_days}d window."
            ),
        )

    if classification in {
        LifecycleClassification.COMPLETED_ARTIFACT,
        LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT,
    }:
        eligible_at = ref_utc + timedelta(days=policy.completed_artifact_retention_days)
        return RetentionDecision(
            eligible=now_utc >= eligible_at,
            eligible_at=eligible_at,
            reason=(
                f"Artifact past {policy.completed_artifact_retention_days}d retention window."
                if now_utc >= eligible_at
                else f"Artifact retained within {policy.completed_artifact_retention_days}d window."
            ),
        )

    if classification == LifecycleClassification.QUARANTINED_ARTIFACT:
        eligible_at = ref_utc + timedelta(days=policy.quarantine_recovery_days)
        return RetentionDecision(
            eligible=now_utc >= eligible_at,
            eligible_at=eligible_at,
            reason=(
                f"Quarantined artifact past {policy.quarantine_recovery_days}d recovery window."
                if now_utc >= eligible_at
                else f"Quarantined artifact still within {policy.quarantine_recovery_days}d recovery window."
            ),
        )

    return RetentionDecision(
        eligible=False,
        eligible_at=None,
        reason=f"Unhandled classification '{classification.value}'; failing closed.",
    )
