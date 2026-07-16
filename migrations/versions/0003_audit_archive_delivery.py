"""Add fenced audit archive delivery state.

Revision ID: 0003
Revises: 0002
Create Date: 2026-07-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE audit_outbox
        ADD COLUMN claim_token uuid,
        ADD COLUMN claimed_at timestamptz,
        ADD COLUMN archive_object_uri text,
        ADD COLUMN archive_object_version text,
        ADD COLUMN archive_content_hash bytea,
        ADD COLUMN kafka_partition integer,
        ADD COLUMN kafka_offset bigint,
        ADD CONSTRAINT audit_outbox_attempt_count_nonnegative CHECK (attempt_count >= 0);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE audit_outbox
        DROP CONSTRAINT audit_outbox_attempt_count_nonnegative,
        DROP COLUMN kafka_offset,
        DROP COLUMN kafka_partition,
        DROP COLUMN archive_content_hash,
        DROP COLUMN archive_object_version,
        DROP COLUMN archive_object_uri,
        DROP COLUMN claimed_at,
        DROP COLUMN claim_token;
        """
    )
