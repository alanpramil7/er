from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from company_resolver.modules.batch.model import (
    BatchProposal,
    BatchRecord,
    BatchRun,
    BatchRunRequest,
    BatchRunResult,
    BatchSnapshot,
    PairMatch,
)
from company_resolver.modules.batch.service import BatchResolutionModule


class RecordingBatchStore:
    def __init__(self, snapshot: BatchSnapshot) -> None:
        self.snapshot = snapshot
        self.created_run_ids: list[UUID] = []
        self.running_run_ids: list[UUID] = []
        self.completed: list[tuple[UUID, tuple[BatchProposal, ...]]] = []

    def completed_result(self, run_id: UUID) -> BatchRunResult | None:
        return None

    def create_run(self, run: BatchRun) -> None:
        self.created_run_ids.append(run.batch_run_id)

    def export_snapshot(
        self,
        *,
        run_id: UUID,
        artifact_directory: Path,
        normalization_version: str,
    ) -> BatchSnapshot:
        return self.snapshot

    def mark_running(self, run_id: UUID, started_at: datetime) -> None:
        self.running_run_ids.append(run_id)

    def complete_run(
        self,
        *,
        run_id: UUID,
        proposals: tuple[BatchProposal, ...],
        artifact_uri: str,
        metrics: Mapping[str, object],
        completed_at: datetime,
    ) -> None:
        self.completed.append((run_id, proposals))

    def fail_run(self, run_id: UUID, error: str, completed_at: datetime) -> None:
        raise AssertionError(f"unexpected failure: {error}")


class FixedMatcher:
    @property
    def backend(self) -> Literal["duckdb"]:
        return "duckdb"

    def __init__(self, matches: tuple[PairMatch, ...]) -> None:
        self.matches = matches

    def preflight(self) -> None:
        pass

    def match(self, snapshot: BatchSnapshot, *, random_seed: int) -> tuple[PairMatch, ...]:
        return self.matches


def test_shadow_batch_records_assignment_proposal_without_applying_it(tmp_path: Path) -> None:
    source_record_id = uuid4()
    company_id = uuid4()
    source = BatchRecord(
        record_key=f"source:{source_record_id}",
        record_kind="source",
        source_record_id=source_record_id,
        company_id=None,
        current_company_id=None,
        residency_partition="UK",
        security_classification="internal",
        normalized_name="acme limited",
        jurisdiction_code="GB",
        registration_id="12345678",
        lei=None,
        bank_golden_key=None,
        domain="acme.example",
        locality="london",
        postal_code="SW1A1AA",
    )
    company = BatchRecord(
        record_key=f"company:{company_id}",
        record_kind="company",
        source_record_id=None,
        company_id=company_id,
        current_company_id=None,
        residency_partition="UK",
        security_classification="internal",
        normalized_name="acme ltd",
        jurisdiction_code="GB",
        registration_id="12345678",
        lei=None,
        bank_golden_key=None,
        domain="acme.example",
        locality="london",
        postal_code="SW1A1AA",
    )
    snapshot = BatchSnapshot(
        reference=str(tmp_path / "snapshot" / "manifest.json"),
        records=(source, company),
        source_cannot_links=frozenset(),
        company_cannot_links=frozenset(),
    )
    store = RecordingBatchStore(snapshot)
    matcher = FixedMatcher(
        (
            PairMatch(
                left_record_key=source.record_key,
                right_record_key=company.record_key,
                match_probability=0.999,
                match_weight=12.0,
                evidence={"gamma_registration_id": 1},
            ),
        )
    )
    run_id = uuid4()
    module = BatchResolutionModule(
        store=store,
        matcher=matcher,
        clock=lambda: datetime(2026, 7, 17, tzinfo=UTC),
    )

    result = module.run(
        BatchRunRequest(
            batch_run_id=run_id,
            backend="duckdb",
            artifact_directory=tmp_path,
            ruleset_version="batch-ruleset-v1",
            model_version="splink-fixed-v1",
            threshold_version="batch-thresholds-v1",
            normalization_version="normalization-v1",
            code_version="test-code",
            random_seed=7716,
            assignment_threshold=0.95,
            review_threshold=0.70,
        )
    )

    assert result.status == "completed"
    assert len(result.proposals) == 1
    proposal = result.proposals[0]
    assert proposal.proposal_type == "assignment"
    assert proposal.status == "shadow"
    assert proposal.source_record_id == source_record_id
    assert proposal.company_id == company_id
    assert proposal.proposed_state["shadow_only"] is True
    assert proposal.proposed_state["current_company_id"] is None
    assert store.created_run_ids == [run_id]
    assert store.running_run_ids == [run_id]
    assert store.completed[0][0] == run_id


def test_fuzzy_only_batch_candidate_is_review_not_assignment(tmp_path: Path) -> None:
    source_record_id = uuid4()
    company_id = uuid4()
    source = BatchRecord(
        record_key=f"source:{source_record_id}",
        record_kind="source",
        source_record_id=source_record_id,
        company_id=None,
        current_company_id=None,
        residency_partition="UK",
        security_classification="internal",
        normalized_name="acme trading limited",
        jurisdiction_code="GB",
        registration_id="11111111",
        lei=None,
        bank_golden_key=None,
        domain="acme.example",
        locality="london",
        postal_code="SW1A1AA",
    )
    company = BatchRecord(
        record_key=f"company:{company_id}",
        record_kind="company",
        source_record_id=None,
        company_id=company_id,
        current_company_id=None,
        residency_partition="UK",
        security_classification="internal",
        normalized_name="acme trading ltd",
        jurisdiction_code="GB",
        registration_id="22222222",
        lei=None,
        bank_golden_key=None,
        domain="acme.example",
        locality="london",
        postal_code="SW1A1AA",
    )
    snapshot = BatchSnapshot(
        reference=str(tmp_path / "snapshot" / "manifest.json"),
        records=(source, company),
        source_cannot_links=frozenset(),
        company_cannot_links=frozenset(),
    )
    module = BatchResolutionModule(
        store=RecordingBatchStore(snapshot),
        matcher=FixedMatcher(
            (
                PairMatch(
                    left_record_key=source.record_key,
                    right_record_key=company.record_key,
                    match_probability=0.999,
                    match_weight=12.0,
                    evidence={"gamma_normalized_name": 1, "gamma_domain": 1},
                ),
            )
        ),
        clock=lambda: datetime(2026, 7, 17, tzinfo=UTC),
    )

    result = module.run(
        BatchRunRequest(
            batch_run_id=uuid4(),
            backend="duckdb",
            artifact_directory=tmp_path,
            ruleset_version="batch-ruleset-v1",
            model_version="splink-fixed-v1",
            threshold_version="batch-thresholds-v1",
            normalization_version="normalization-v1",
            code_version="test-code",
            random_seed=7716,
            assignment_threshold=0.95,
            review_threshold=0.70,
        )
    )

    assert len(result.proposals) == 1
    assert result.proposals[0].proposal_type == "review"
    assert result.proposals[0].evidence["exact_identity_keys"] == ()
