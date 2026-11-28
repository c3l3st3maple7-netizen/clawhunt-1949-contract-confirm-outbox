"""Tables for the confirmation step: contract, extracted fields, block-level problems,
field snapshot, outbox event, and the two records the confirmation writes.

Every business table carries the platform's common columns (id, org_id, site_id, created_at,
created_by, updated_at, deleted_at) through ``BusinessRow``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

# The snapshot and the outbox payload are JSONB on PostgreSQL 16 (the deployment) and JSON on
# SQLite (the test run), so both carry the same Python dict shape in either database.
JSONPayload = JSON().with_variant(JSONB(), "postgresql")


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class BusinessRow:
    """The common business-table columns: UUID id, organisation and site, audit stamps, soft delete."""

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False, default="org-demo")
    site_id: Mapped[str] = mapped_column(String(36), nullable=False, default="site-demo")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="system")
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=_now, onupdate=_now
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Contract(BusinessRow, Base):
    __tablename__ = "doc_contract"

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="review_pending")
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False, default="doc-extract-3.2")
    member_company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_field_editor: Mapped[str | None] = mapped_column(String(36), nullable=True)
    confirmed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    fields: Mapped[list["ContractField"]] = relationship(back_populates="contract", cascade="all, delete-orphan")
    problems: Mapped[list["ContractProblem"]] = relationship(back_populates="contract", cascade="all, delete-orphan")


class ContractField(BusinessRow, Base):
    __tablename__ = "doc_contract_field"

    contract_id: Mapped[str] = mapped_column(ForeignKey("doc_contract.id", ondelete="CASCADE"), nullable=False)
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(nullable=False, default=0.0)
    flagged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="extracted")  # extracted | confirmed | edited
    requires_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    contract: Mapped[Contract] = relationship(back_populates="fields")


class ContractProblem(BusinessRow, Base):
    __tablename__ = "doc_contract_problem"

    contract_id: Mapped[str] = mapped_column(ForeignKey("doc_contract.id", ondelete="CASCADE"), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(8), nullable=False, default="block")  # block | warn
    field_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    contract: Mapped[Contract] = relationship(back_populates="problems")


class ContractSnapshot(BusinessRow, Base):
    __tablename__ = "doc_contract_snapshot"

    contract_id: Mapped[str] = mapped_column(ForeignKey("doc_contract.id"), nullable=False, unique=True)
    payload: Mapped[dict] = mapped_column(JSONPayload, nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)


class OutboxEvent(BusinessRow, Base):
    __tablename__ = "doc_outbox"

    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSONPayload, nullable=False, default=dict)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MembershipRecord(BusinessRow, Base):
    __tablename__ = "doc_membership_record"

    contract_id: Mapped[str] = mapped_column(ForeignKey("doc_contract.id"), nullable=False)
    company_id: Mapped[str] = mapped_column(String(36), nullable=False)
    tier: Mapped[str] = mapped_column(String(32), nullable=False)
    seats: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    start_date: Mapped[str] = mapped_column(String(10), nullable=False)
    end_date: Mapped[str] = mapped_column(String(10), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class TransactionRecord(BusinessRow, Base):
    __tablename__ = "doc_transaction_record"

    contract_id: Mapped[str] = mapped_column(ForeignKey("doc_contract.id"), nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="membership_fee")
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
