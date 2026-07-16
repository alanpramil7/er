from pathlib import Path
from uuid import uuid4

from company_resolver.modules.batch.matching import DuckDBSplinkMatcher
from company_resolver.modules.batch.model import BatchRecord, BatchSnapshot


def test_duckdb_splink_scores_blocked_pairs_with_interpretable_evidence(tmp_path: Path) -> None:
    source_record_id = uuid4()
    company_id = uuid4()
    snapshot = BatchSnapshot(
        reference=str(tmp_path / "manifest.json"),
        records=(
            BatchRecord(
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
            ),
            BatchRecord(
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
            ),
        ),
        source_cannot_links=frozenset(),
        company_cannot_links=frozenset(),
    )

    matches = DuckDBSplinkMatcher(prediction_threshold=0.70).match(snapshot, random_seed=7716)

    assert len(matches) == 1
    match = matches[0]
    assert {match.left_record_key, match.right_record_key} == {
        f"source:{source_record_id}",
        f"company:{company_id}",
    }
    assert match.match_probability > 0.99
    assert match.evidence["gamma_registration_id"] == 1
    assert match.evidence["gamma_domain"] == 1


def test_duckdb_splink_does_not_generate_cross_residency_pairs(tmp_path: Path) -> None:
    source_record_id = uuid4()
    company_id = uuid4()
    snapshot = BatchSnapshot(
        reference=str(tmp_path / "manifest.json"),
        records=(
            BatchRecord(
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
            ),
            BatchRecord(
                record_key=f"company:{company_id}",
                record_kind="company",
                source_record_id=None,
                company_id=company_id,
                current_company_id=None,
                residency_partition="EU",
                security_classification="internal",
                normalized_name="acme limited",
                jurisdiction_code="GB",
                registration_id="12345678",
                lei=None,
                bank_golden_key=None,
                domain="acme.example",
                locality="london",
                postal_code="SW1A1AA",
            ),
        ),
        source_cannot_links=frozenset(),
        company_cannot_links=frozenset(),
    )

    matches = DuckDBSplinkMatcher(prediction_threshold=0.0).match(snapshot, random_seed=7716)

    assert matches == ()
