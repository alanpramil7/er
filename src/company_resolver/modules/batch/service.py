from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import cast
from uuid import UUID

from company_resolver.modules.batch.model import (
    BatchMatcher,
    BatchProposal,
    BatchRecord,
    BatchRun,
    BatchRunRequest,
    BatchRunResult,
    BatchSnapshot,
    BatchStore,
    PairMatch,
)


class BatchResolutionModule:
    """Runs probabilistic linkage as a proposal-only shadow workflow."""

    def __init__(
        self,
        *,
        store: BatchStore,
        matcher: BatchMatcher,
        clock: Callable[[], datetime],
    ) -> None:
        self._store = store
        self._matcher = matcher
        self._clock = clock

    def run(self, request: BatchRunRequest) -> BatchRunResult:
        self._validate_request(request)
        replay = self._store.completed_result(request.batch_run_id)
        if replay is not None:
            return replay

        snapshot_reference = str(
            (request.artifact_directory / str(request.batch_run_id) / "manifest.json").resolve()
        )
        self._store.create_run(
            BatchRun(
                batch_run_id=request.batch_run_id,
                status="planned",
                backend=request.backend,
                snapshot_reference=snapshot_reference,
                ruleset_version=request.ruleset_version,
                model_version=request.model_version,
                threshold_version=request.threshold_version,
                normalization_version=request.normalization_version,
                code_version=request.code_version,
                random_seed=request.random_seed,
                created_at=self._clock(),
            )
        )
        try:
            self._matcher.preflight()
            snapshot = self._store.export_snapshot(
                run_id=request.batch_run_id,
                artifact_directory=request.artifact_directory,
                normalization_version=request.normalization_version,
            )
            self._store.mark_running(request.batch_run_id, self._clock())
            matches = self._matcher.match(snapshot, random_seed=request.random_seed)
            proposals = self._plan_shadow_proposals(snapshot, matches, request)
            artifact_uri = str(Path(snapshot.reference).parent)
            metrics: dict[str, object] = {
                "record_count": len(snapshot.records),
                "pair_count": len(matches),
                "proposal_count": len(proposals),
                "proposal_counts": self._proposal_counts(proposals),
                "shadow_only": True,
            }
            completed_at = self._clock()
            self._store.complete_run(
                run_id=request.batch_run_id,
                proposals=proposals,
                artifact_uri=artifact_uri,
                metrics=metrics,
                completed_at=completed_at,
            )
            return BatchRunResult(
                batch_run_id=request.batch_run_id,
                status="completed",
                snapshot_reference=snapshot.reference,
                artifact_uri=artifact_uri,
                proposals=proposals,
                metrics=MappingProxyType(metrics),
            )
        except Exception as error:
            self._store.fail_run(request.batch_run_id, str(error), self._clock())
            raise

    def _validate_request(self, request: BatchRunRequest) -> None:
        if request.backend != self._matcher.backend:
            raise ValueError("batch request backend does not match the configured matcher")
        if not 0.0 <= request.review_threshold <= request.assignment_threshold <= 1.0:
            raise ValueError("batch thresholds must satisfy 0 <= review <= assignment <= 1")

    def _plan_shadow_proposals(
        self,
        snapshot: BatchSnapshot,
        matches: tuple[PairMatch, ...],
        request: BatchRunRequest,
    ) -> tuple[BatchProposal, ...]:
        records = {record.record_key: record for record in snapshot.records}
        proposals: list[BatchProposal] = []
        seen: set[tuple[object, ...]] = set()
        for pair in sorted(
            matches,
            key=lambda item: (-item.match_probability, item.left_record_key, item.right_record_key),
        ):
            if pair.match_probability < request.review_threshold:
                continue
            left = records[pair.left_record_key]
            right = records[pair.right_record_key]
            proposal = self._proposal_for_pair(snapshot, left, right, pair, request)
            if proposal is None:
                continue
            key = (
                proposal.proposal_type,
                proposal.source_record_id,
                proposal.company_id,
                str(proposal.proposed_state),
            )
            if key not in seen:
                proposals.append(proposal)
                seen.add(key)
        return tuple(proposals)

    def _proposal_for_pair(
        self,
        snapshot: BatchSnapshot,
        left: BatchRecord,
        right: BatchRecord,
        pair: PairMatch,
        request: BatchRunRequest,
    ) -> BatchProposal | None:
        exact_keys = self._exact_identity_keys(left, right)
        evidence = MappingProxyType(
            {
                "backend": request.backend,
                "match_probability": pair.match_probability,
                "match_weight": pair.match_weight,
                "exact_identity_keys": exact_keys,
                "features": dict(pair.evidence),
                "ruleset_version": request.ruleset_version,
                "model_version": request.model_version,
                "threshold_version": request.threshold_version,
                "normalization_version": request.normalization_version,
            }
        )
        source, company = self._source_and_company(left, right)
        if source is not None and company is not None:
            return self._source_company_proposal(
                snapshot, source, company, pair.match_probability, exact_keys, evidence, request
            )
        return self._same_kind_proposal(
            snapshot, left, right, pair.match_probability, exact_keys, evidence, request
        )

    def _source_company_proposal(
        self,
        snapshot: BatchSnapshot,
        source: BatchRecord,
        company: BatchRecord,
        probability: float,
        exact_keys: tuple[str, ...],
        evidence: Mapping[str, object],
        request: BatchRunRequest,
    ) -> BatchProposal | None:
        assert source.source_record_id is not None
        assert company.company_id is not None
        if source.current_company_id == company.company_id:
            return None
        if (source.source_record_id, company.company_id) in snapshot.source_cannot_links:
            return self._proposal(
                "cannot_link",
                source.source_record_id,
                company.company_id,
                current_company_id=source.current_company_id,
                target_company_id=company.company_id,
                reason="active_source_company_cannot_link",
                evidence=evidence,
            )
        if exact_keys and probability >= request.assignment_threshold:
            return self._proposal(
                "assignment",
                source.source_record_id,
                company.company_id,
                current_company_id=source.current_company_id,
                target_company_id=company.company_id,
                reason="exact_identity_supported_shadow_assignment",
                evidence=evidence,
            )
        return self._proposal(
            "review",
            source.source_record_id,
            company.company_id,
            current_company_id=source.current_company_id,
            target_company_id=company.company_id,
            reason="probabilistic_candidate_requires_review",
            evidence=evidence,
        )

    def _same_kind_proposal(
        self,
        snapshot: BatchSnapshot,
        left: BatchRecord,
        right: BatchRecord,
        probability: float,
        exact_keys: tuple[str, ...],
        evidence: Mapping[str, object],
        request: BatchRunRequest,
    ) -> BatchProposal | None:
        left_company = left.company_id or left.current_company_id
        right_company = right.company_id or right.current_company_id
        if left_company is not None and left_company == right_company:
            return None
        if left_company is not None and right_company is not None:
            ordered = tuple(sorted((left_company, right_company), key=str))
            if ordered in snapshot.company_cannot_links:
                return self._proposal(
                    "cannot_link",
                    left.source_record_id or right.source_record_id,
                    left_company,
                    other_company_id=right_company,
                    reason="active_company_cannot_link",
                    evidence=evidence,
                )
            if exact_keys and probability >= request.assignment_threshold:
                return self._proposal(
                    "merge",
                    left.source_record_id or right.source_record_id,
                    left_company,
                    other_company_id=right_company,
                    reason="exact_identity_supported_shadow_merge",
                    evidence=evidence,
                )
        return self._proposal(
            "review",
            left.source_record_id or right.source_record_id,
            left_company or right_company,
            left_record_key=left.record_key,
            right_record_key=right.record_key,
            reason="probabilistic_cluster_change_requires_review",
            evidence=evidence,
        )

    @staticmethod
    def _source_and_company(
        left: BatchRecord, right: BatchRecord
    ) -> tuple[BatchRecord | None, BatchRecord | None]:
        if left.record_kind == "source" and right.record_kind == "company":
            return left, right
        if right.record_kind == "source" and left.record_kind == "company":
            return right, left
        return None, None

    @staticmethod
    def _exact_identity_keys(left: BatchRecord, right: BatchRecord) -> tuple[str, ...]:
        keys: list[str] = []
        for name in ("registration_id", "lei", "bank_golden_key"):
            left_value = getattr(left, name)
            right_value = getattr(right, name)
            if left_value and left_value == right_value:
                keys.append(name)
        return tuple(keys)

    @staticmethod
    def _proposal(
        proposal_type: str,
        source_record_id: UUID | None,
        company_id: UUID | None,
        *,
        evidence: Mapping[str, object],
        **state: object,
    ) -> BatchProposal:
        from company_resolver.modules.batch.model import ProposalType

        proposed_state = {
            "shadow_only": True,
            **{key: BatchResolutionModule._state_value(value) for key, value in state.items()},
        }
        return BatchProposal(
            proposal_type=cast(ProposalType, proposal_type),
            source_record_id=source_record_id,
            company_id=company_id,
            proposed_state=MappingProxyType(proposed_state),
            evidence=evidence,
        )

    @staticmethod
    def _state_value(value: object) -> object:
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, tuple):
            sequence = cast(tuple[object, ...], value)
            return tuple(BatchResolutionModule._state_value(item) for item in sequence)
        return value

    @staticmethod
    def _proposal_counts(proposals: tuple[BatchProposal, ...]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for proposal in proposals:
            counts[proposal.proposal_type] = counts.get(proposal.proposal_type, 0) + 1
        return counts
