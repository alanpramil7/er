"""Create the authoritative temporal company identity model.

Revision ID: 0001
Revises:
Create Date: 2026-07-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


DDL = r"""
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE FUNCTION reject_immutable_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '55000';
END;
$$;

CREATE TABLE source_record (
    source_record_id uuid PRIMARY KEY,
    source_system text NOT NULL,
    source_native_key text NOT NULL,
    source_version text NOT NULL,
    schema_version text NOT NULL,
    extraction_version text NOT NULL,
    payload_hash bytea NOT NULL CHECK (octet_length(payload_hash) > 0),
    raw_object_uri text NOT NULL,
    raw_object_etag text,
    source_event_time timestamptz,
    ingested_at timestamptz NOT NULL,
    data_owner text NOT NULL,
    residency_partition text NOT NULL,
    security_classification text NOT NULL,
    UNIQUE (source_system, source_native_key, source_version),
    UNIQUE (source_system, source_native_key, payload_hash)
);
CREATE TRIGGER source_record_immutable
BEFORE UPDATE OR DELETE ON source_record
FOR EACH ROW EXECUTE FUNCTION reject_immutable_change();

CREATE TABLE source_record_processing (
    source_record_id uuid PRIMARY KEY REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    processing_status text NOT NULL CHECK (
        processing_status IN (
            'recorded', 'normalizing', 'normalized', 'resolving', 'resolved', 'failed'
        )
    ),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error_code text,
    last_error_detail text,
    normalization_version text,
    resolution_run_id uuid,
    updated_at timestamptz NOT NULL
);

CREATE TABLE source_company_attribute (
    source_attribute_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_record_id uuid NOT NULL REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    attribute_type text NOT NULL,
    source_field text NOT NULL,
    raw_value_hash bytea NOT NULL,
    raw_value_reference text,
    normalized_value jsonb NOT NULL,
    normalization_version text NOT NULL,
    verification_status text NOT NULL CHECK (
        verification_status IN ('unverified', 'verified', 'rejected', 'not_applicable')
    ),
    parsing_status text NOT NULL CHECK (parsing_status IN ('parsed', 'partial', 'failed')),
    warnings jsonb NOT NULL DEFAULT '[]'::jsonb,
    source_tier smallint CHECK (source_tier IS NULL OR source_tier > 0),
    recorded_at timestamptz NOT NULL,
    UNIQUE (source_record_id, attribute_type, source_field, normalization_version)
);
CREATE INDEX source_company_attribute_lookup_idx
ON source_company_attribute (attribute_type, source_record_id);

CREATE TABLE ingestion_idempotency (
    idempotency_scope text NOT NULL,
    idempotency_key text NOT NULL,
    request_hash bytea NOT NULL,
    source_record_id uuid NOT NULL REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    result jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    PRIMARY KEY (idempotency_scope, idempotency_key)
);

CREATE TABLE canonical_company (
    company_id uuid PRIMARY KEY,
    current_entity_version bigint NOT NULL CHECK (current_entity_version > 0),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    retired_at timestamptz,
    merged_into_company_id uuid REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    residency_partition text NOT NULL,
    security_classification text NOT NULL,
    CHECK (merged_into_company_id IS NULL OR merged_into_company_id <> company_id),
    CHECK (retired_at IS NULL OR retired_at >= created_at)
);

CREATE TABLE canonical_company_version (
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    entity_version bigint NOT NULL CHECK (entity_version > 0),
    preferred_legal_name text NOT NULL,
    jurisdiction_code text,
    legal_form_code text,
    lifecycle_status text NOT NULL,
    incorporated_on date,
    dissolved_on date,
    survivorship_ruleset_version text NOT NULL,
    source_operation_id uuid,
    source_decision_id uuid,
    effective_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL,
    profile_hash bytea NOT NULL,
    PRIMARY KEY (company_id, entity_version),
    CHECK (dissolved_on IS NULL OR incorporated_on IS NULL OR dissolved_on >= incorporated_on)
);
CREATE TRIGGER canonical_company_version_immutable
BEFORE UPDATE OR DELETE ON canonical_company_version
FOR EACH ROW EXECUTE FUNCTION reject_immutable_change();

CREATE TABLE company_name (
    company_name_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    name_type text NOT NULL,
    raw_name text NOT NULL,
    normalized_name text NOT NULL,
    compact_name text,
    token_sorted_name text,
    language_code text,
    script_code text,
    transliteration_method text,
    normalization_version text NOT NULL,
    is_preferred boolean NOT NULL DEFAULT false,
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz,
    introducing_entity_version bigint NOT NULL CHECK (introducing_entity_version > 0),
    retiring_entity_version bigint CHECK (
        retiring_entity_version IS NULL
        OR retiring_entity_version > introducing_entity_version
    ),
    CHECK (valid_to IS NULL OR valid_to > valid_from)
);
CREATE INDEX company_name_company_current_idx ON company_name (company_id, valid_to);
CREATE INDEX company_name_trgm_idx ON company_name USING gin (normalized_name gin_trgm_ops);
CREATE UNIQUE INDEX company_name_one_current_preferred_idx
ON company_name (company_id) WHERE is_preferred AND valid_to IS NULL;

CREATE TABLE company_identifier (
    company_identifier_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    identifier_type text NOT NULL,
    authority text,
    jurisdiction_code text,
    raw_value text NOT NULL,
    normalized_value text NOT NULL,
    check_status text,
    verification_status text NOT NULL CHECK (
        verification_status IN ('unverified', 'verified', 'rejected')
    ),
    is_authoritative boolean NOT NULL DEFAULT false,
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz,
    introducing_entity_version bigint NOT NULL CHECK (introducing_entity_version > 0),
    retiring_entity_version bigint CHECK (
        retiring_entity_version IS NULL
        OR retiring_entity_version > introducing_entity_version
    ),
    CHECK (valid_to IS NULL OR valid_to > valid_from),
    CHECK (NOT is_authoritative OR verification_status = 'verified')
);
CREATE INDEX company_identifier_exact_idx
ON company_identifier (identifier_type, authority, jurisdiction_code, normalized_value);
CREATE UNIQUE INDEX company_identifier_active_authoritative_unique_idx
ON company_identifier (identifier_type, authority, jurisdiction_code, normalized_value)
NULLS NOT DISTINCT
WHERE valid_to IS NULL AND verification_status = 'verified' AND is_authoritative;

CREATE TABLE company_address (
    company_address_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    address_type text NOT NULL,
    raw_address text NOT NULL,
    normalized_address text NOT NULL,
    address_components jsonb NOT NULL DEFAULT '{}'::jsonb,
    country_code text,
    postal_code text,
    locality text,
    verification_status text NOT NULL,
    normalization_version text NOT NULL,
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz,
    introducing_entity_version bigint NOT NULL CHECK (introducing_entity_version > 0),
    retiring_entity_version bigint,
    CHECK (valid_to IS NULL OR valid_to > valid_from)
);
CREATE INDEX company_address_company_current_idx ON company_address (company_id, valid_to);
CREATE INDEX company_address_trgm_idx
ON company_address USING gin (normalized_address gin_trgm_ops);

CREATE TABLE company_domain (
    company_domain_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    raw_domain text NOT NULL,
    normalized_domain text NOT NULL,
    registrable_domain text NOT NULL,
    verification_status text NOT NULL,
    is_group_domain boolean NOT NULL DEFAULT false,
    is_service_provider boolean NOT NULL DEFAULT false,
    normalization_version text NOT NULL,
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz,
    introducing_entity_version bigint NOT NULL CHECK (introducing_entity_version > 0),
    retiring_entity_version bigint,
    CHECK (valid_to IS NULL OR valid_to > valid_from)
);
CREATE INDEX company_domain_exact_idx ON company_domain (normalized_domain, valid_to);

CREATE TABLE company_phone (
    company_phone_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    phone_type text NOT NULL,
    raw_phone text NOT NULL,
    normalized_e164 text,
    country_code text,
    verification_status text NOT NULL,
    normalization_version text NOT NULL,
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz,
    introducing_entity_version bigint NOT NULL CHECK (introducing_entity_version > 0),
    retiring_entity_version bigint,
    CHECK (valid_to IS NULL OR valid_to > valid_from)
);
CREATE INDEX company_phone_exact_idx ON company_phone (normalized_e164, valid_to);

CREATE TABLE match_decision (
    decision_id uuid PRIMARY KEY,
    source_record_id uuid NOT NULL REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    candidate_company_id uuid REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    decision text NOT NULL CHECK (
        decision IN (
            'create', 'assign', 'review', 'reject', 'merge', 'split', 'pin', 'unpin', 'reverse'
        )
    ),
    match_probability numeric(8,7) CHECK (
        match_probability IS NULL OR (match_probability >= 0 AND match_probability <= 1)
    ),
    confidence_band text NOT NULL,
    decision_origin text NOT NULL,
    ruleset_version text NOT NULL,
    model_version text,
    threshold_version text NOT NULL,
    normalization_version text NOT NULL,
    actor_id text,
    reason_code text NOT NULL,
    supersedes_decision_id uuid REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    created_at timestamptz NOT NULL
);
CREATE INDEX match_decision_source_idx ON match_decision (source_record_id, created_at DESC);
CREATE TRIGGER match_decision_immutable
BEFORE UPDATE OR DELETE ON match_decision
FOR EACH ROW EXECUTE FUNCTION reject_immutable_change();

CREATE TABLE match_feature_evidence (
    decision_id uuid NOT NULL REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    feature_name text NOT NULL,
    evidence_kind text NOT NULL,
    source_value_hash bytea,
    candidate_value_hash bytea,
    comparison_level text NOT NULL,
    feature_value double precision,
    match_weight double precision,
    explanation text NOT NULL,
    ruleset_version text NOT NULL,
    PRIMARY KEY (decision_id, feature_name)
);
CREATE TRIGGER match_feature_evidence_immutable
BEFORE UPDATE OR DELETE ON match_feature_evidence
FOR EACH ROW EXECUTE FUNCTION reject_immutable_change();

CREATE TABLE source_company_assignment (
    assignment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_record_id uuid NOT NULL REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    decision_id uuid NOT NULL REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    assignment_status text NOT NULL CHECK (
        assignment_status IN ('active', 'superseded', 'reversed')
    ),
    valid_during tstzrange NOT NULL,
    entity_version bigint NOT NULL CHECK (entity_version > 0),
    recorded_at timestamptz NOT NULL,
    CHECK (NOT isempty(valid_during)),
    CHECK (lower(valid_during) IS NOT NULL),
    CHECK (lower_inc(valid_during) AND NOT upper_inc(valid_during)),
    EXCLUDE USING gist (
        source_record_id WITH =,
        valid_during WITH &&
    ) WHERE (assignment_status = 'active')
);
CREATE INDEX source_company_assignment_company_idx
ON source_company_assignment (company_id, assignment_status);

CREATE TABLE company_cannot_link (
    cannot_link_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    lower_company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    higher_company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    reason_code text NOT NULL,
    decision_id uuid REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    active boolean NOT NULL DEFAULT true,
    created_by_actor_id text NOT NULL,
    created_at timestamptz NOT NULL,
    retired_at timestamptz,
    CHECK (lower_company_id < higher_company_id),
    CHECK (retired_at IS NULL OR retired_at >= created_at)
);
CREATE UNIQUE INDEX company_cannot_link_active_unique_idx
ON company_cannot_link (lower_company_id, higher_company_id) WHERE active;

CREATE TABLE source_company_cannot_link (
    cannot_link_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_record_id uuid NOT NULL REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    reason_code text NOT NULL,
    decision_id uuid REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    active boolean NOT NULL DEFAULT true,
    created_by_actor_id text NOT NULL,
    created_at timestamptz NOT NULL,
    retired_at timestamptz
);
CREATE UNIQUE INDEX source_company_cannot_link_active_unique_idx
ON source_company_cannot_link (source_record_id, company_id) WHERE active;

CREATE TABLE assignment_pin (
    assignment_pin_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_record_id uuid NOT NULL REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    decision_id uuid NOT NULL REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    active boolean NOT NULL DEFAULT true,
    valid_during tstzrange NOT NULL,
    created_by_actor_id text NOT NULL,
    created_at timestamptz NOT NULL,
    EXCLUDE USING gist (
        source_record_id WITH =,
        valid_during WITH &&
    ) WHERE (active)
);

CREATE TABLE steward_review (
    review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_record_id uuid NOT NULL REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    status text NOT NULL CHECK (status IN ('open', 'claimed', 'decided', 'cancelled')),
    priority integer NOT NULL DEFAULT 0,
    reason_code text NOT NULL,
    ruleset_version text NOT NULL,
    model_version text,
    threshold_version text NOT NULL,
    assigned_actor_id text,
    created_at timestamptz NOT NULL,
    due_at timestamptz,
    decided_at timestamptz,
    applied_decision_id uuid REFERENCES match_decision(decision_id) ON DELETE RESTRICT
);
CREATE INDEX steward_review_queue_idx ON steward_review (status, priority DESC, created_at);

CREATE TABLE steward_review_candidate (
    review_id uuid NOT NULL REFERENCES steward_review(review_id) ON DELETE RESTRICT,
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    rank integer NOT NULL CHECK (rank > 0),
    match_probability numeric(8,7),
    evidence_summary jsonb NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (review_id, company_id),
    UNIQUE (review_id, rank)
);

CREATE TABLE entity_operation (
    operation_id uuid PRIMARY KEY,
    operation_type text NOT NULL CHECK (
        operation_type IN ('merge', 'split', 'pin', 'unpin', 'reverse')
    ),
    status text NOT NULL CHECK (
        status IN (
            'previewed', 'requested', 'approved', 'rejected', 'applied', 'expired', 'reversed'
        )
    ),
    requester_actor_id text NOT NULL,
    dual_control_required boolean NOT NULL,
    idempotency_key text NOT NULL,
    request_hash bytea NOT NULL,
    reason_code text NOT NULL,
    justification text NOT NULL,
    preview_hash bytea NOT NULL,
    preview_expires_at timestamptz NOT NULL,
    before_state_hash bytea,
    expected_versions jsonb NOT NULL DEFAULT '{}'::jsonb,
    effective_at timestamptz,
    requested_at timestamptz NOT NULL,
    applied_at timestamptz,
    applied_decision_id uuid REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    reverses_operation_id uuid REFERENCES entity_operation(operation_id) ON DELETE RESTRICT,
    UNIQUE (requester_actor_id, idempotency_key)
);

CREATE TABLE entity_operation_target (
    operation_id uuid NOT NULL REFERENCES entity_operation(operation_id) ON DELETE RESTRICT,
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    expected_entity_version bigint NOT NULL CHECK (expected_entity_version > 0),
    target_role text NOT NULL,
    PRIMARY KEY (operation_id, company_id)
);

CREATE TABLE entity_operation_assignment (
    operation_id uuid NOT NULL REFERENCES entity_operation(operation_id) ON DELETE RESTRICT,
    assignment_id uuid NOT NULL
        REFERENCES source_company_assignment(assignment_id) ON DELETE RESTRICT,
    from_company_id uuid REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    to_company_id uuid REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    PRIMARY KEY (operation_id, assignment_id)
);

CREATE TABLE entity_operation_approval (
    operation_id uuid NOT NULL REFERENCES entity_operation(operation_id) ON DELETE RESTRICT,
    approver_actor_id text NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approve', 'reject')),
    reason text NOT NULL,
    decided_at timestamptz NOT NULL,
    PRIMARY KEY (operation_id, approver_actor_id)
);
CREATE TRIGGER entity_operation_approval_immutable
BEFORE UPDATE OR DELETE ON entity_operation_approval
FOR EACH ROW EXECUTE FUNCTION reject_immutable_change();

CREATE FUNCTION enforce_distinct_operation_approver() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    requester text;
    requires_dual_control boolean;
BEGIN
    SELECT requester_actor_id, dual_control_required
    INTO requester, requires_dual_control
    FROM entity_operation
    WHERE operation_id = NEW.operation_id;

    IF requires_dual_control AND requester = NEW.approver_actor_id THEN
        RAISE EXCEPTION 'requester cannot approve a dual-control operation'
            USING ERRCODE = '23514', CONSTRAINT = 'entity_operation_distinct_approver';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER entity_operation_distinct_approver
BEFORE INSERT ON entity_operation_approval
FOR EACH ROW EXECUTE FUNCTION enforce_distinct_operation_approver();

CREATE TABLE company_relationship (
    relationship_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    from_company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    to_company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    relationship_type text NOT NULL,
    ownership_percentage numeric(7,4) CHECK (
        ownership_percentage IS NULL OR (ownership_percentage >= 0 AND ownership_percentage <= 100)
    ),
    valid_during daterange,
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    confidence_band text NOT NULL,
    residency_partition text NOT NULL,
    security_classification text NOT NULL,
    CHECK (from_company_id <> to_company_id)
);
CREATE INDEX company_relationship_from_idx
ON company_relationship (from_company_id, relationship_type);
CREATE INDEX company_relationship_to_idx
ON company_relationship (to_company_id, relationship_type);

CREATE TABLE related_record (
    related_record_id uuid PRIMARY KEY,
    record_type text NOT NULL,
    source_system text NOT NULL,
    source_native_key text NOT NULL,
    summary jsonb NOT NULL,
    occurred_at timestamptz,
    residency_partition text NOT NULL,
    security_classification text NOT NULL,
    created_at timestamptz NOT NULL,
    UNIQUE (source_system, record_type, source_native_key)
);

CREATE TABLE related_record_link (
    related_record_link_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    related_record_id uuid NOT NULL REFERENCES related_record(related_record_id) ON DELETE RESTRICT,
    relationship_type text NOT NULL,
    confidence_band text NOT NULL,
    valid_during tstzrange,
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    created_at timestamptz NOT NULL,
    UNIQUE (company_id, related_record_id, relationship_type)
);
CREATE INDEX related_record_link_company_idx
ON related_record_link (company_id, relationship_type);

CREATE TABLE outbox_event (
    event_id uuid PRIMARY KEY,
    aggregate_type text NOT NULL,
    aggregate_id uuid NOT NULL,
    aggregate_version bigint NOT NULL CHECK (aggregate_version >= 0),
    event_type text NOT NULL,
    payload jsonb NOT NULL,
    occurred_at timestamptz NOT NULL,
    available_at timestamptz NOT NULL,
    published_at timestamptz,
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error text,
    UNIQUE (aggregate_type, aggregate_id, aggregate_version, event_type)
);
CREATE INDEX outbox_event_pending_idx
ON outbox_event (available_at, occurred_at) WHERE published_at IS NULL;

CREATE TABLE outbox_delivery (
    event_id uuid NOT NULL REFERENCES outbox_event(event_id) ON DELETE RESTRICT,
    destination text NOT NULL,
    delivery_key text NOT NULL,
    status text NOT NULL CHECK (status IN ('pending', 'delivered', 'failed')),
    attempt_count integer NOT NULL DEFAULT 0,
    last_attempt_at timestamptz,
    delivered_at timestamptz,
    last_error text,
    PRIMARY KEY (event_id, destination)
);

CREATE TABLE processed_event (
    consumer_name text NOT NULL,
    event_id uuid NOT NULL,
    event_type text NOT NULL,
    processed_at timestamptz NOT NULL,
    result_hash bytea,
    PRIMARY KEY (consumer_name, event_id)
);

CREATE TABLE consumer_checkpoint (
    consumer_name text NOT NULL,
    topic text NOT NULL,
    partition_id integer NOT NULL,
    offset_value bigint NOT NULL,
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (consumer_name, topic, partition_id)
);

CREATE TABLE projection_state (
    projection_name text NOT NULL,
    aggregate_id uuid NOT NULL,
    aggregate_version bigint NOT NULL,
    projection_version text NOT NULL,
    content_hash bytea NOT NULL,
    projected_at timestamptz NOT NULL,
    physical_index text,
    PRIMARY KEY (projection_name, aggregate_id)
);

CREATE TABLE dead_letter_event (
    dead_letter_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    consumer_name text NOT NULL,
    event_id uuid,
    event_type text,
    payload jsonb NOT NULL,
    error_code text NOT NULL,
    error_detail text NOT NULL,
    failed_at timestamptz NOT NULL,
    retry_count integer NOT NULL DEFAULT 0,
    resolved_at timestamptz,
    resolution_note text
);

CREATE TABLE batch_run (
    batch_run_id uuid PRIMARY KEY,
    status text NOT NULL CHECK (
        status IN ('planned', 'running', 'completed', 'failed', 'cancelled')
    ),
    backend text NOT NULL,
    snapshot_reference text NOT NULL,
    ruleset_version text NOT NULL,
    model_version text,
    threshold_version text NOT NULL,
    normalization_version text NOT NULL,
    code_version text NOT NULL,
    random_seed bigint NOT NULL,
    artifact_uri text,
    metrics jsonb NOT NULL DEFAULT '{}'::jsonb,
    started_at timestamptz,
    completed_at timestamptz,
    created_at timestamptz NOT NULL
);

CREATE TABLE batch_proposal (
    batch_proposal_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_run_id uuid NOT NULL REFERENCES batch_run(batch_run_id) ON DELETE RESTRICT,
    proposal_type text NOT NULL CHECK (
        proposal_type IN ('assignment', 'merge', 'split', 'review', 'cannot_link')
    ),
    source_record_id uuid REFERENCES source_record(source_record_id) ON DELETE RESTRICT,
    company_id uuid REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    proposed_state jsonb NOT NULL,
    evidence jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('shadow', 'approved', 'rejected', 'applied')),
    created_at timestamptz NOT NULL
);
CREATE INDEX batch_proposal_run_idx ON batch_proposal (batch_run_id, status);

CREATE TABLE audit_outbox (
    audit_event_id uuid PRIMARY KEY,
    event_type text NOT NULL,
    actor_id text NOT NULL,
    purpose_code text,
    case_id text,
    trace_id text NOT NULL,
    protected_event jsonb NOT NULL,
    occurred_at timestamptz NOT NULL,
    archived_at timestamptz,
    attempt_count integer NOT NULL DEFAULT 0,
    last_error text
);
CREATE INDEX audit_outbox_pending_idx ON audit_outbox (occurred_at) WHERE archived_at IS NULL;

CREATE TABLE audit_archive_checkpoint (
    archive_name text NOT NULL,
    partition_key text NOT NULL,
    last_audit_event_id uuid,
    last_occurred_at timestamptz,
    object_uri text,
    object_version text,
    content_hash bytea,
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (archive_name, partition_key)
);

CREATE TABLE canonical_commit_idempotency (
    actor_id text NOT NULL,
    idempotency_key text NOT NULL,
    request_hash bytea NOT NULL,
    company_id uuid NOT NULL REFERENCES canonical_company(company_id) ON DELETE RESTRICT,
    decision_id uuid NOT NULL REFERENCES match_decision(decision_id) ON DELETE RESTRICT,
    outbox_event_id uuid NOT NULL REFERENCES outbox_event(event_id) ON DELETE RESTRICT,
    created_at timestamptz NOT NULL,
    PRIMARY KEY (actor_id, idempotency_key)
);

ALTER TABLE canonical_company_version
ADD CONSTRAINT canonical_company_version_source_operation_fk
FOREIGN KEY (source_operation_id) REFERENCES entity_operation(operation_id) ON DELETE RESTRICT;
ALTER TABLE canonical_company_version
ADD CONSTRAINT canonical_company_version_source_decision_fk
FOREIGN KEY (source_decision_id) REFERENCES match_decision(decision_id) ON DELETE RESTRICT;
"""


DROP_OBJECTS = r"""
DROP TABLE IF EXISTS canonical_commit_idempotency CASCADE;
DROP TABLE IF EXISTS audit_archive_checkpoint CASCADE;
DROP TABLE IF EXISTS audit_outbox CASCADE;
DROP TABLE IF EXISTS batch_proposal CASCADE;
DROP TABLE IF EXISTS batch_run CASCADE;
DROP TABLE IF EXISTS dead_letter_event CASCADE;
DROP TABLE IF EXISTS projection_state CASCADE;
DROP TABLE IF EXISTS consumer_checkpoint CASCADE;
DROP TABLE IF EXISTS processed_event CASCADE;
DROP TABLE IF EXISTS outbox_delivery CASCADE;
DROP TABLE IF EXISTS outbox_event CASCADE;
DROP TABLE IF EXISTS related_record_link CASCADE;
DROP TABLE IF EXISTS related_record CASCADE;
DROP TABLE IF EXISTS company_relationship CASCADE;
DROP TABLE IF EXISTS entity_operation_approval CASCADE;
DROP TABLE IF EXISTS entity_operation_assignment CASCADE;
DROP TABLE IF EXISTS entity_operation_target CASCADE;
DROP TABLE IF EXISTS entity_operation CASCADE;
DROP TABLE IF EXISTS steward_review_candidate CASCADE;
DROP TABLE IF EXISTS steward_review CASCADE;
DROP TABLE IF EXISTS assignment_pin CASCADE;
DROP TABLE IF EXISTS source_company_cannot_link CASCADE;
DROP TABLE IF EXISTS company_cannot_link CASCADE;
DROP TABLE IF EXISTS source_company_assignment CASCADE;
DROP TABLE IF EXISTS match_feature_evidence CASCADE;
DROP TABLE IF EXISTS match_decision CASCADE;
DROP TABLE IF EXISTS company_phone CASCADE;
DROP TABLE IF EXISTS company_domain CASCADE;
DROP TABLE IF EXISTS company_address CASCADE;
DROP TABLE IF EXISTS company_identifier CASCADE;
DROP TABLE IF EXISTS company_name CASCADE;
DROP TABLE IF EXISTS canonical_company_version CASCADE;
DROP TABLE IF EXISTS canonical_company CASCADE;
DROP TABLE IF EXISTS ingestion_idempotency CASCADE;
DROP TABLE IF EXISTS source_company_attribute CASCADE;
DROP TABLE IF EXISTS source_record_processing CASCADE;
DROP TABLE IF EXISTS source_record CASCADE;
DROP FUNCTION IF EXISTS enforce_distinct_operation_approver();
DROP FUNCTION IF EXISTS reject_immutable_change();
"""


def upgrade() -> None:
    op.execute(DDL)


def downgrade() -> None:
    op.execute(DROP_OBJECTS)
