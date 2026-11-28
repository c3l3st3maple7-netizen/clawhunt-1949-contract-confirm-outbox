"""contract confirmation: snapshot table, outbox table and their neighbours

Revision ID: 0001_confirm
Revises:
Create Date: 2026-11-27

Every table carries the platform's common business columns: id, org_id, site_id, created_at,
created_by, updated_at, deleted_at. The snapshot and the outbox payload are JSONB on PostgreSQL and
JSON on SQLite.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001_confirm"
down_revision = None
branch_labels = None
depends_on = None

# JSONB on PostgreSQL 16, JSON on SQLite: the same column, the same dict payload.
JSONPayload = sa.JSON().with_variant(JSONB(), "postgresql")


def _id() -> sa.Column:
    return sa.Column("id", sa.String(36), primary_key=True)


def _common() -> list[sa.Column]:
    return [
        sa.Column("org_id", sa.String(36), nullable=False, server_default="org-demo"),
        sa.Column("site_id", sa.String(36), nullable=False, server_default="site-demo"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(36), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "doc_contract",
        _id(),
        sa.Column("status", sa.String(32), nullable=False, server_default="review_pending"),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        sa.Column("member_company_id", sa.String(36), nullable=True),
        sa.Column("last_field_editor", sa.String(36), nullable=True),
        sa.Column("confirmed_by", sa.String(36), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        *_common(),
    )
    op.create_table(
        "doc_contract_field",
        _id(),
        sa.Column("contract_id", sa.String(36), sa.ForeignKey("doc_contract.id", ondelete="CASCADE"), nullable=False),
        sa.Column("field_name", sa.String(64), nullable=False),
        sa.Column("value", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("flagged", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("state", sa.String(16), nullable=False, server_default="extracted"),
        sa.Column("requires_review", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_common(),
    )
    op.create_index("ix_doc_contract_field_contract", "doc_contract_field", ["contract_id"])
    op.create_table(
        "doc_contract_problem",
        _id(),
        sa.Column("contract_id", sa.String(36), sa.ForeignKey("doc_contract.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("level", sa.String(8), nullable=False, server_default="block"),
        sa.Column("field_name", sa.String(64), nullable=True),
        *_common(),
    )
    op.create_index("ix_doc_contract_problem_contract", "doc_contract_problem", ["contract_id"])
    op.create_table(
        "doc_contract_snapshot",
        _id(),
        sa.Column("contract_id", sa.String(36), sa.ForeignKey("doc_contract.id"), nullable=False, unique=True),
        sa.Column("payload", JSONPayload, nullable=False),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        *_common(),
    )
    op.create_table(
        "doc_outbox",
        _id(),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("aggregate_id", sa.String(36), nullable=False),
        sa.Column("payload", JSONPayload, nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        *_common(),
    )
    op.create_index("ix_doc_outbox_aggregate", "doc_outbox", ["aggregate_id"])
    op.create_table(
        "doc_membership_record",
        _id(),
        sa.Column("contract_id", sa.String(36), sa.ForeignKey("doc_contract.id"), nullable=False),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("tier", sa.String(32), nullable=False),
        sa.Column("seats", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("start_date", sa.String(10), nullable=False),
        sa.Column("end_date", sa.String(10), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        *_common(),
    )
    op.create_index("ix_doc_membership_record_contract", "doc_membership_record", ["contract_id"])
    op.create_table(
        "doc_transaction_record",
        _id(),
        sa.Column("contract_id", sa.String(36), sa.ForeignKey("doc_contract.id"), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("kind", sa.String(32), nullable=False, server_default="membership_fee"),
        sa.Column("due_date", sa.String(10), nullable=True),
        *_common(),
    )
    op.create_index("ix_doc_transaction_record_contract", "doc_transaction_record", ["contract_id"])


def downgrade() -> None:
    for table in (
        "doc_transaction_record",
        "doc_membership_record",
        "doc_outbox",
        "doc_contract_snapshot",
        "doc_contract_problem",
        "doc_contract_field",
        "doc_contract",
    ):
        op.drop_table(table)
