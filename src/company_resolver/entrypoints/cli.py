# pyright: reportAny=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
import argparse
import asyncio
import json
from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
from anyio import to_thread
from opensearchpy import AsyncOpenSearch
from psycopg.types.json import Jsonb

from company_resolver.adapters.kafka import KafkaEventProducer
from company_resolver.adapters.opensearch.projection_index import OpenSearchProjectionIndex
from company_resolver.adapters.postgres.audit import PostgresAuditModule
from company_resolver.adapters.postgres.audit_archive import PostgresAuditArchiveStore
from company_resolver.adapters.postgres.canonical_store import PostgresCanonicalStore
from company_resolver.adapters.postgres.normalized_attribute_store import (
    PostgresNormalizedAttributeStore,
)
from company_resolver.adapters.postgres.outbox import PostgresOutboxStore
from company_resolver.adapters.postgres.projection import (
    PostgresCompanyProjectionSource,
    PostgresProjectionStateStore,
)
from company_resolver.adapters.postgres.projection_catalog import PostgresProjectionCatalog
from company_resolver.adapters.postgres.resolution import (
    PostgresResolutionRepository,
    PostgresReviewStore,
)
from company_resolver.adapters.s3.audit_archive import S3AuditArchive
from company_resolver.adapters.s3.raw_archive import S3RawArchive
from company_resolver.config.settings import get_settings
from company_resolver.domain.model import (
    CompanyIdentifier,
    CompanyProfile,
    DecisionKind,
    Idempotency,
    IdentifierVerification,
    ResolutionPlan,
)
from company_resolver.modules.audit import AuditArchiveWorker, AuditEvent
from company_resolver.modules.events import OutboxPublisher
from company_resolver.modules.ingestion.service import IngestionCommand, IngestionModule
from company_resolver.modules.normalization.model import NormalizationContext, NormalizationInput
from company_resolver.modules.normalization.service import NormalizationModule
from company_resolver.modules.projection.administration import (
    ProjectionRebuilder,
    ProjectionReconciler,
)
from company_resolver.modules.resolution.model import ResolutionRunContext
from company_resolver.modules.resolution.service import ResolutionModule
from tools.synthetic.generator import SyntheticGenerator, SyntheticSourceRecord, load_profiles

SEED_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
SEED_ACTOR = "deterministic-synthetic-seed"


async def _projection_command(*, command: str, repair: bool, suffix: str | None) -> None:
    settings = get_settings()
    client = AsyncOpenSearch(
        hosts=[settings.opensearch_url], timeout=30, max_retries=3, retry_on_timeout=True
    )
    source = PostgresCompanyProjectionSource(settings.projector_database_url)
    state = PostgresProjectionStateStore(settings.projector_database_url)
    catalog = PostgresProjectionCatalog(settings.projector_database_url)
    index = OpenSearchProjectionIndex(
        client=client,
        alias=settings.opensearch_index_alias,
        index_prefix=settings.opensearch_index_prefix,
        mapping_path=settings.opensearch_mapping_path,
    )
    try:
        if command == "rebuild":
            result = await ProjectionRebuilder(
                source=source,
                catalog=catalog,
                state=state,
                index=index,
                projection_name=settings.projection_name,
                projection_version=settings.projection_version,
            ).rebuild(suffix=suffix)
        else:
            result = await ProjectionReconciler(
                source=source,
                catalog=catalog,
                state=state,
                index=index,
                projection_name=settings.projection_name,
                projection_version=settings.projection_version,
            ).reconcile(repair=repair)
        print(json.dumps(asdict(result), default=str, sort_keys=True))
    finally:
        await client.close()


def _idem(key: str) -> Idempotency:
    return Idempotency(key=key, request_hash=sha256(key.encode()).digest(), actor_id=SEED_ACTOR)


def _assigned_company(database_url: str, source_record_id: UUID) -> UUID | None:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            """
            SELECT company_id FROM source_company_assignment
            WHERE source_record_id = %s AND assignment_status = 'active'
              AND valid_during @> now()
            ORDER BY recorded_at DESC LIMIT 1
            """,
            (source_record_id,),
        ).fetchone()
    return cast(UUID, row[0]) if row is not None else None


def _profile_for(record: SyntheticSourceRecord) -> CompanyProfile:
    payload = record.payload
    raw_identifiers = payload.get("identifiers", ())
    identifiers: list[CompanyIdentifier] = []
    if isinstance(raw_identifiers, list):
        for raw in raw_identifiers:
            if not isinstance(raw, Mapping):
                continue
            value = str(raw.get("value", "")).strip()
            if not value:
                continue
            verified = bool(raw.get("verified", False))
            identifier_type = str(raw.get("type", "unknown"))
            identifiers.append(
                CompanyIdentifier(
                    identifier_type=identifier_type,
                    authority=str(raw["authority"]) if raw.get("authority") else None,
                    jurisdiction_code=str(raw["jurisdiction"])
                    if raw.get("jurisdiction")
                    else None,
                    raw_value=value,
                    normalized_value="".join(value.split()).upper(),
                    verification_status=IdentifierVerification.VERIFIED
                    if verified
                    else IdentifierVerification.UNVERIFIED,
                    is_authoritative=verified
                    and identifier_type in {"registration_number", "lei", "bank_golden_key"},
                )
            )
    return CompanyProfile(
        preferred_legal_name=str(payload.get("legal_name") or record.native_key),
        jurisdiction_code=str(payload["jurisdiction_code"])
        if payload.get("jurisdiction_code")
        else None,
        legal_form_code=None,
        lifecycle_status="active",
        survivorship_ruleset_version="survivorship-v1",
        residency_partition=record.residency_partition,
        security_classification="INTERNAL",
        identifiers=tuple(identifiers),
    )


def _manual_create_plan(
    record: SyntheticSourceRecord, source_record_id: UUID, decided_at: datetime
) -> ResolutionPlan:
    return ResolutionPlan(
        source_record_id=source_record_id,
        decision=DecisionKind.CREATE,
        candidate_company_id=None,
        expected_company_version=None,
        profile=_profile_for(record),
        evidence=(),
        reason_code="SEED_STEWARD_APPROVED_CREATE",
        ruleset_version="ruleset-v1",
        normalization_version="normalization-v1",
        decided_at=decided_at,
    )


def _enrich_company(
    database_url: str,
    *,
    record: SyntheticSourceRecord,
    source_record_id: UUID,
    company_id: UUID,
    valid_from: datetime,
) -> None:
    payload = record.payload
    with psycopg.connect(database_url) as connection:
        for raw_domain in cast(list[object], payload.get("domains", [])):
            domain = str(raw_domain).strip().casefold()
            if not domain:
                continue
            connection.execute(
                """
                INSERT INTO company_domain (
                    company_id, raw_domain, normalized_domain, registrable_domain,
                    verification_status, normalization_version, source_record_id,
                    valid_from, introducing_entity_version
                )
                SELECT %s, %s, %s, %s, 'verified', 'normalization-v1', %s, %s,
                       current_entity_version
                FROM canonical_company
                WHERE company_id = %s
                  AND NOT EXISTS (
                    SELECT 1 FROM company_domain
                    WHERE company_id = %s AND normalized_domain = %s AND valid_to IS NULL
                  )
                """,
                (
                    company_id,
                    domain,
                    domain,
                    domain,
                    source_record_id,
                    valid_from,
                    company_id,
                    company_id,
                    domain,
                ),
            )
        for raw_address in cast(list[object], payload.get("addresses", [])):
            if not isinstance(raw_address, Mapping):
                continue
            components = {str(key): value for key, value in raw_address.items()}
            normalized = " ".join(str(value).strip().casefold() for value in components.values())
            connection.execute(
                """
                INSERT INTO company_address (
                    company_id, address_type, raw_address, normalized_address,
                    address_components, country_code, postal_code, locality,
                    verification_status, normalization_version, source_record_id,
                    valid_from, introducing_entity_version
                )
                SELECT %s, 'registered', %s, %s, %s, %s, %s, %s, 'verified',
                       'normalization-v1', %s, %s, current_entity_version
                FROM canonical_company
                WHERE company_id = %s
                  AND NOT EXISTS (
                    SELECT 1 FROM company_address
                    WHERE company_id = %s AND normalized_address = %s AND valid_to IS NULL
                  )
                """,
                (
                    company_id,
                    json.dumps(components, sort_keys=True),
                    normalized,
                    Jsonb(components),
                    components.get("country"),
                    components.get("postal_code"),
                    components.get("city"),
                    source_record_id,
                    valid_from,
                    company_id,
                    company_id,
                    normalized,
                ),
            )


def _seed_relationships(database_url: str, companies: Mapping[str, UUID]) -> None:
    parent = companies.get("parent")
    subsidiary = companies.get("subsidiary")
    if parent is None or subsidiary is None:
        return
    related_id = uuid5(NAMESPACE_URL, "m77:seed:related-record:account-1")
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO company_relationship (
                from_company_id, to_company_id, relationship_type, ownership_percentage,
                confidence_band, residency_partition, security_classification
            )
            SELECT %s, %s, 'PARENT', 100, 'exact', 'UK', 'INTERNAL'
            WHERE NOT EXISTS (
                SELECT 1 FROM company_relationship
                WHERE from_company_id = %s AND to_company_id = %s
                  AND relationship_type = 'PARENT'
            )
            """,
            (parent, subsidiary, parent, subsidiary),
        )
        connection.execute(
            """
            INSERT INTO related_record (
                related_record_id, record_type, source_system, source_native_key,
                summary, residency_partition, security_classification, created_at
            ) VALUES (%s, 'account', 'crm', 'SEED-ACCOUNT-1', %s, 'UK', 'INTERNAL', %s)
            ON CONFLICT (source_system, record_type, source_native_key) DO NOTHING
            """,
            (related_id, Jsonb({"display": "Synthetic operating account"}), SEED_EPOCH),
        )
        connection.execute(
            """
            INSERT INTO related_record_link (
                company_id, related_record_id, relationship_type,
                confidence_band, created_at
            ) VALUES (%s, %s, 'OWNS', 'exact', %s)
            ON CONFLICT (company_id, related_record_id, relationship_type) DO NOTHING
            """,
            (subsidiary, related_id, SEED_EPOCH),
        )


def _seed_aliases(database_url: str, companies: Mapping[str, UUID]) -> None:
    aliases = {
        "subsidiary": ("Acme Banking", "acme banking"),
        "multilingual-native": ("AKME Bank", "akme bank"),
    }
    with psycopg.connect(database_url) as connection:
        for record_id, (raw_name, normalized) in aliases.items():
            company_id = companies.get(record_id)
            if company_id is None:
                continue
            connection.execute(
                """
                INSERT INTO company_name (
                    company_id, name_type, raw_name, normalized_name, compact_name,
                    token_sorted_name, language_code, script_code,
                    transliteration_method, normalization_version, is_preferred,
                    valid_from, introducing_entity_version
                )
                SELECT %s, 'alias', %s, %s, replace(%s, ' ', ''), %s, 'en', 'Latn',
                       %s, 'normalization-v1', false, %s, current_entity_version
                FROM canonical_company
                WHERE company_id = %s
                  AND NOT EXISTS (
                    SELECT 1 FROM company_name
                    WHERE company_id = %s AND normalized_name = %s AND valid_to IS NULL
                  )
                """,
                (
                    company_id,
                    raw_name,
                    normalized,
                    normalized,
                    normalized,
                    "ICU-Any-Latin" if record_id == "multilingual-native" else None,
                    SEED_EPOCH,
                    company_id,
                    company_id,
                    normalized,
                ),
            )


async def _publish_pending_outbox() -> int:
    settings = get_settings()
    producer = KafkaEventProducer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id="company-resolver-seed-publisher",
    )
    publisher = OutboxPublisher(
        outbox=PostgresOutboxStore(settings.worker_database_url), producer=producer
    )
    delivered = 0
    await producer.start()
    try:
        while True:
            result = await publisher.publish_batch(limit=settings.outbox_batch_size)
            delivered += result.delivered
            if result.claimed == 0:
                break
            if result.failed:
                raise RuntimeError(f"failed to publish {result.failed} outbox events")
    finally:
        await producer.stop()
    return delivered


async def _archive_pending_audit() -> int:
    settings = get_settings()
    producer = KafkaEventProducer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id="company-resolver-seed-audit-archiver",
    )
    worker = AuditArchiveWorker(
        store=PostgresAuditArchiveStore(settings.worker_database_url),
        archive=S3AuditArchive(
            endpoint_url=settings.s3_endpoint_url,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            bucket=settings.s3_audit_bucket,
        ),
        producer=producer,
    )
    archived = 0
    await producer.start()
    try:
        while True:
            result = await worker.archive_batch(limit=settings.audit_archive_batch_size)
            archived += result.archived
            if result.claimed == 0:
                break
            if result.failed:
                raise RuntimeError(f"failed to archive {result.failed} audit events")
    finally:
        await producer.stop()
    return archived


async def _seed(profile_name: str) -> None:
    settings = get_settings()
    profiles = load_profiles("tools/synthetic/profiles.yaml")
    if profile_name not in profiles:
        raise SystemExit(f"unknown synthetic profile: {profile_name}")
    corpus = SyntheticGenerator(seed=7716).generate(profiles[profile_name])
    canonical_store = PostgresCanonicalStore(settings.worker_database_url)
    normalized_store = PostgresNormalizedAttributeStore(settings.worker_database_url)
    ingestion = IngestionModule(
        archive=S3RawArchive(
            endpoint_url=settings.s3_endpoint_url,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            bucket=settings.s3_raw_bucket,
            region_name="us-east-1",
        ),
        canonical_store=canonical_store,
    )
    normalizer = NormalizationModule.from_config_directory("config/normalization")
    repository = PostgresResolutionRepository(settings.worker_database_url)
    resolver = ResolutionModule.from_config_directory(
        "config/resolution",
        attributes=normalized_store,
        candidates=repository,
        constraints=repository,
        reviews=PostgresReviewStore(settings.worker_database_url),
    )
    companies: dict[str, UUID] = {}
    outcome_counts: dict[str, int] = {}
    for index, record in enumerate(corpus.source_records):
        observed_at = SEED_EPOCH + timedelta(seconds=index)
        ingested = ingestion.ingest(
            IngestionCommand(
                source_system=record.source_system,
                source_native_key=record.native_key,
                source_version="1",
                schema_version="synthetic-v1",
                extraction_version=corpus.generator_version,
                payload=dict(record.payload),
                source_event_time=observed_at,
                ingested_at=observed_at,
                data_owner="synthetic-fixture",
                residency_partition=record.residency_partition,
                security_classification="INTERNAL",
                idempotency_key=f"seed:ingest:{record.record_id}",
                actor_id=SEED_ACTOR,
            )
        )
        normalized = normalizer.normalize(
            NormalizationInput(
                source_record_id=ingested.source_record.source_record_id,
                payload=record.payload,
                observed_at=observed_at,
            ),
            NormalizationContext(
                jurisdiction_code=str(record.payload.get("jurisdiction_code"))
                if record.payload.get("jurisdiction_code")
                else None,
                default_phone_region="GB",
            ),
        )
        normalized_store.persist(normalized)
        company_id = _assigned_company(
            settings.worker_database_url, ingested.source_record.source_record_id
        )
        if company_id is None:
            outcome = resolver.resolve(
                ingested.source_record.source_record_id,
                ResolutionRunContext(
                    run_id=uuid5(NAMESPACE_URL, f"m77:seed:{profile_name}:{record.record_id}"),
                    jurisdiction_code=str(record.payload.get("jurisdiction_code"))
                    if record.payload.get("jurisdiction_code")
                    else None,
                    residency_partition=record.residency_partition,
                    security_classification="INTERNAL",
                    decided_at=observed_at,
                ),
            )
            outcome_counts[outcome.plan.decision.value] = (
                outcome_counts.get(outcome.plan.decision.value, 0) + 1
            )
            plan = outcome.plan
            if plan.decision not in {DecisionKind.CREATE, DecisionKind.ASSIGN}:
                if record.record_id == "sparse":
                    continue
                plan = _manual_create_plan(
                    record, ingested.source_record.source_record_id, observed_at
                )
            committed = canonical_store.commit(
                plan, _idem(f"seed:{profile_name}:commit:{record.record_id}")
            )
            company_id = committed.company.company_id
        companies[record.record_id] = company_id
        _enrich_company(
            settings.worker_database_url,
            record=record,
            source_record_id=ingested.source_record.source_record_id,
            company_id=company_id,
            valid_from=observed_at,
        )
    _seed_aliases(settings.worker_database_url, companies)
    _seed_relationships(settings.worker_database_url, companies)
    audit_id = uuid5(NAMESPACE_URL, f"m77:seed:{profile_name}:audit")
    PostgresAuditModule(settings.database_url).record(
        AuditEvent(
            audit_event_id=audit_id,
            event_type="seed.completed",
            actor_id=SEED_ACTOR,
            purpose_code="OPERATIONS",
            case_id=None,
            trace_id=f"seed-{profile_name}",
            protected_event={
                "profile": profile_name,
                "record_count": len(corpus.source_records),
                "generator_version": corpus.generator_version,
            },
            occurred_at=SEED_EPOCH,
        )
    )
    published = await _publish_pending_outbox()
    archived = await _archive_pending_audit()
    if published:
        await _projection_command(
            command="rebuild",
            repair=False,
            suffix=f"seed-{profile_name}-{datetime.now(UTC):%Y%m%d%H%M%S}",
        )
    else:
        await _projection_command(command="reconcile", repair=True, suffix=None)
    print(
        json.dumps(
            {
                "archived_audit_events": archived,
                "company_count": len(companies),
                "generator_version": corpus.generator_version,
                "outcomes": outcome_counts,
                "profile": profile_name,
                "published_events": published,
                "source_record_count": len(corpus.source_records),
                "status": "seeded",
            },
            sort_keys=True,
        )
    )


def _write_verify_artifacts(profile_name: str, checks: Mapping[str, Any]) -> None:
    artifacts = Path("artifacts")
    artifacts.mkdir(exist_ok=True)
    json_path = artifacts / f"verify-{profile_name}.json"
    markdown_path = artifacts / f"verify-{profile_name}.md"
    json_path.write_text(json.dumps(checks, indent=2, sort_keys=True, default=str) + "\n")
    lines = [
        f"# Verification report: {profile_name}",
        "",
        f"Status: **{checks['status']}**",
        "",
        "## Checks",
        "",
        *[
            f"- `{key}`: `{json.dumps(value, default=str, sort_keys=True)}`"
            for key, value in checks.items()
            if key not in {"failures", "status"}
        ],
    ]
    failures = cast(list[str], checks["failures"])
    if failures:
        lines.extend(["", "## Failures", "", *[f"- {item}" for item in failures]])
    markdown_path.write_text("\n".join(lines) + "\n")


async def _verify(profile_name: str) -> None:
    settings = get_settings()
    profiles = load_profiles("tools/synthetic/profiles.yaml")
    if profile_name not in profiles:
        raise SystemExit(f"unknown synthetic profile: {profile_name}")
    expected_sources = profiles[profile_name].source_record_count
    await _publish_pending_outbox()
    await _archive_pending_audit()
    client = AsyncOpenSearch(hosts=[settings.opensearch_url], timeout=30)
    index = OpenSearchProjectionIndex(
        client=client,
        alias=settings.opensearch_index_alias,
        index_prefix=settings.opensearch_index_prefix,
        mapping_path=settings.opensearch_mapping_path,
    )
    checks: dict[str, Any] = {}
    try:
        with psycopg.connect(settings.worker_database_url) as connection:
            counts = connection.execute(
                """
                SELECT
                  (SELECT count(*) FROM source_record WHERE data_owner = 'synthetic-fixture'),
                  (SELECT count(DISTINCT source_record_id) FROM source_company_attribute),
                  (SELECT count(*) FROM canonical_company WHERE retired_at IS NULL),
                  (SELECT count(*) FROM source_company_assignment
                     WHERE assignment_status = 'active' AND valid_during @> now()),
                  (SELECT count(*) FROM outbox_event WHERE published_at IS NULL),
                  (SELECT count(*) FROM audit_outbox WHERE archived_at IS NULL),
                  (SELECT count(*) FROM audit_archive_checkpoint),
                  (SELECT count(*) FROM company_relationship),
                  (SELECT count(*) FROM related_record_link)
                """
            ).fetchone()
            assert counts is not None
            source_count, normalized_count, company_count, assignment_count = map(
                int, counts[:4]
            )
            checks.update(
                {
                    "source_records": source_count,
                    "normalized_sources": normalized_count,
                    "canonical_companies": company_count,
                    "active_assignments": assignment_count,
                    "pending_outbox": int(counts[4]),
                    "pending_audit_outbox": int(counts[5]),
                    "audit_checkpoints": int(counts[6]),
                    "company_relationships": int(counts[7]),
                    "related_record_links": int(counts[8]),
                }
            )
            duplicate_assignments = connection.execute(
                """
                SELECT count(*) FROM (
                    SELECT source_record_id FROM source_company_assignment
                    WHERE assignment_status = 'active' AND valid_during @> now()
                    GROUP BY source_record_id HAVING count(*) > 1
                ) duplicates
                """
            ).fetchone()
            assert duplicate_assignments is not None
            checks["duplicate_active_assignments"] = int(duplicate_assignments[0])
            hard_negative = connection.execute(
                """
                SELECT count(DISTINCT assignment.company_id)
                FROM source_record source
                JOIN source_company_assignment assignment
                  ON assignment.source_record_id = source.source_record_id
                 AND assignment.assignment_status = 'active'
                 AND assignment.valid_during @> now()
                WHERE source.source_native_key IN ('HN-A', 'HN-B')
                """
            ).fetchone()
            assert hard_negative is not None
            checks["hard_negative_distinct_companies"] = int(hard_negative[0])
        alias_targets = await index.alias_targets()
        checks["projection_alias_targets"] = list(alias_targets)
        checks["projection_documents"] = await index.count()
        checks["expected_source_records"] = expected_sources
        failures = []
        if checks["source_records"] < expected_sources:
            failures.append("synthetic source record count is below the profile requirement")
        if checks["normalized_sources"] < expected_sources:
            failures.append("not every synthetic source was normalized")
        if checks["canonical_companies"] < expected_sources - 2:
            failures.append("canonical assignments are unexpectedly incomplete")
        if checks["pending_outbox"] != 0:
            failures.append("event outbox did not drain")
        if checks["pending_audit_outbox"] != 0 or checks["audit_checkpoints"] < 1:
            failures.append("audit archive did not checkpoint")
        if checks["duplicate_active_assignments"] != 0:
            failures.append("a source has duplicate active assignments")
        if checks["hard_negative_distinct_companies"] != 2:
            failures.append("hard-negative oracle records were not kept separate")
        if checks["company_relationships"] < 1 or checks["related_record_links"] < 1:
            failures.append("representative relationships were not seeded")
        if len(alias_targets) != 1:
            failures.append("projection alias does not target exactly one index")
        if checks["projection_documents"] != checks["canonical_companies"]:
            failures.append("projection document count does not match canonical company count")
        checks["failures"] = failures
        checks["status"] = "passed" if not failures else "failed"
    finally:
        await client.close()
    await to_thread.run_sync(_write_verify_artifacts, profile_name, checks)
    print(json.dumps(checks, sort_keys=True, default=str))
    if checks["failures"]:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Company entity resolver administration")
    subparsers = parser.add_subparsers(dest="command", required=True)
    seed = subparsers.add_parser("seed")
    seed.add_argument("--profile", default="tiny")
    verify = subparsers.add_parser("verify")
    verify.add_argument("--profile", default="ci")
    projection = subparsers.add_parser("projection")
    projection_commands = projection.add_subparsers(dest="projection_command", required=True)
    reconcile = projection_commands.add_parser("reconcile")
    reconcile.add_argument("--repair", action="store_true")
    rebuild = projection_commands.add_parser("rebuild")
    rebuild.add_argument("--suffix")
    arguments = parser.parse_args()
    if arguments.command == "seed":
        asyncio.run(_seed(str(arguments.profile)))
    elif arguments.command == "verify":
        asyncio.run(_verify(str(arguments.profile)))
    elif arguments.command == "projection":
        asyncio.run(
            _projection_command(
                command=arguments.projection_command,
                repair=bool(getattr(arguments, "repair", False)),
                suffix=getattr(arguments, "suffix", None),
            )
        )
