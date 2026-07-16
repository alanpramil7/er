"""Persist stewardship operation payloads and application results.

Revision ID: 0002
Revises: 0001
Create Date: 2026-07-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE entity_operation
        ADD COLUMN operation_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
        ADD COLUMN result jsonb,
        ADD COLUMN applied_by_actor_id text;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE entity_operation
        DROP COLUMN applied_by_actor_id,
        DROP COLUMN result,
        DROP COLUMN operation_payload;
        """
    )
