from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

import pytest

from company_resolver.entrypoints.batch import run
from company_resolver.modules.batch.model import (
    BatchProposal,
    BatchRun,
    BatchRunResult,
    BatchSnapshot,
    PairMatch,
)


class EmptyStore:
    def completed_result(self, run_id: UUID) -> BatchRunResult | None:
        return None

    def create_run(self, run: BatchRun) -> None:
        pass

    def export_snapshot(
        self,
        *,
        run_id: UUID,
        artifact_directory: Path,
        normalization_version: str,
    ) -> BatchSnapshot:
        return BatchSnapshot(
            reference=str(artifact_directory / str(run_id) / "manifest.json"),
            records=(),
            source_cannot_links=frozenset(),
            company_cannot_links=frozenset(),
        )

    def mark_running(self, run_id: UUID, started_at: datetime) -> None:
        pass

    def complete_run(
        self,
        *,
        run_id: UUID,
        proposals: tuple[BatchProposal, ...],
        artifact_uri: str,
        metrics: Mapping[str, object],
        completed_at: datetime,
    ) -> None:
        pass

    def fail_run(self, run_id: UUID, error: str, completed_at: datetime) -> None:
        raise AssertionError(error)


class EmptyMatcher:
    @property
    def backend(self) -> Literal["duckdb"]:
        return "duckdb"

    def preflight(self) -> None:
        pass

    def match(self, snapshot: BatchSnapshot, *, random_seed: int) -> tuple[PairMatch, ...]:
        return ()


def test_batch_entrypoint_runs_duckdb_in_shadow_mode_and_reports_run(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run_id = UUID("018f77a2-88a0-7d6e-b437-8f058d45c001")
    store = EmptyStore()
    matcher = EmptyMatcher()

    exit_code = run(
        [
            "resolve",
            "--backend",
            "duckdb",
            "--run-id",
            str(run_id),
            "--artifact-directory",
            str(tmp_path),
            "--database-url",
            "postgresql://unused",
        ],
        store_factory=lambda _: store,
        matcher_factory=lambda backend, master, threshold, driver_memory: matcher,
        clock=lambda: datetime(2026, 7, 17, tzinfo=UTC),
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert str(run_id) in output
    assert '"status":"completed"' in output
    assert '"shadow_only":true' in output
