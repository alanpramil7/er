from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

BatchBackend = Literal["duckdb", "spark"]
BatchRunStatus = Literal["planned", "running", "completed", "failed", "cancelled"]
ProposalType = Literal["assignment", "merge", "split", "review", "cannot_link"]
ProposalStatus = Literal["shadow"]
RecordKind = Literal["source", "company"]


@dataclass(frozen=True, slots=True)
class BatchRecord:
    record_key: str
    record_kind: RecordKind
    source_record_id: UUID | None
    company_id: UUID | None
    current_company_id: UUID | None
    residency_partition: str
    security_classification: str
    normalized_name: str | None
    jurisdiction_code: str | None
    registration_id: str | None
    lei: str | None
    bank_golden_key: str | None
    domain: str | None
    locality: str | None
    postal_code: str | None


@dataclass(frozen=True, slots=True)
class BatchSnapshot:
    reference: str
    records: tuple[BatchRecord, ...]
    source_cannot_links: frozenset[tuple[UUID, UUID]]
    company_cannot_links: frozenset[tuple[UUID, UUID]]


@dataclass(frozen=True, slots=True)
class PairMatch:
    left_record_key: str
    right_record_key: str
    match_probability: float
    match_weight: float
    evidence: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class BatchProposal:
    proposal_type: ProposalType
    source_record_id: UUID | None
    company_id: UUID | None
    proposed_state: Mapping[str, object]
    evidence: Mapping[str, object]
    status: ProposalStatus = "shadow"


@dataclass(frozen=True, slots=True)
class BatchRunRequest:
    batch_run_id: UUID
    backend: BatchBackend
    artifact_directory: Path
    ruleset_version: str
    model_version: str | None
    threshold_version: str
    normalization_version: str
    code_version: str
    random_seed: int
    assignment_threshold: float
    review_threshold: float


@dataclass(frozen=True, slots=True)
class BatchRun:
    batch_run_id: UUID
    status: BatchRunStatus
    backend: BatchBackend
    snapshot_reference: str
    ruleset_version: str
    model_version: str | None
    threshold_version: str
    normalization_version: str
    code_version: str
    random_seed: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class BatchRunResult:
    batch_run_id: UUID
    status: BatchRunStatus
    snapshot_reference: str
    artifact_uri: str | None
    proposals: tuple[BatchProposal, ...]
    metrics: Mapping[str, object]


class BatchStore(Protocol):
    def completed_result(self, run_id: UUID) -> BatchRunResult | None: ...

    def create_run(self, run: BatchRun) -> None: ...

    def export_snapshot(
        self,
        *,
        run_id: UUID,
        artifact_directory: Path,
        normalization_version: str,
    ) -> BatchSnapshot: ...

    def mark_running(self, run_id: UUID, started_at: datetime) -> None: ...

    def complete_run(
        self,
        *,
        run_id: UUID,
        proposals: tuple[BatchProposal, ...],
        artifact_uri: str,
        metrics: Mapping[str, object],
        completed_at: datetime,
    ) -> None: ...

    def fail_run(self, run_id: UUID, error: str, completed_at: datetime) -> None: ...


class BatchMatcher(Protocol):
    @property
    def backend(self) -> BatchBackend: ...

    def preflight(self) -> None: ...

    def match(self, snapshot: BatchSnapshot, *, random_seed: int) -> tuple[PairMatch, ...]: ...
