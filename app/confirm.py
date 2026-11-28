"""POST confirm / reject, with the whole state change in one transaction."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .crm import CompanyDirectory
from .models import Contract, ContractSnapshot, MembershipRecord, OutboxEvent, TransactionRecord
from .service import (
    Unmet,
    build_preview,
    desired_records,
    evaluate_preconditions,
    existing_snapshot,
    resolve_member_company,
    snapshot_payload,
)

CONFIRM_PERMISSION = "doc.contract.confirm"


class NotFound(Exception):
    pass


class PermissionDenied(Exception):
    pass


class SecondReviewerRequired(Exception):
    pass


class AlreadyConfirmed(Exception):
    """A confirmed contract cannot be rejected: the snapshot and the records already exist."""


class ConfirmBlocked(Exception):
    def __init__(self, unmet: list[Unmet]) -> None:
        super().__init__("confirm blocked")
        self.unmet = unmet


@dataclass
class ConfirmResult:
    snapshot_id: str
    created: bool
    status: str
    confirmed_by: str | None
    outbox_event_id: str | None
    replayed: bool


def _load(session: Session, contract_id: str) -> Contract:
    # Lock the row for the whole transaction on PostgreSQL, so two reviewers who press confirm at
    # the same time are serialised; SQLite ignores the hint and the unique snapshot row is the guard.
    contract = session.get(Contract, contract_id, with_for_update=True)
    if contract is None or contract.deleted_at is not None:
        raise NotFound(contract_id)
    return contract


def confirm_contract(
    session_factory,
    contract_id: str,
    *,
    actor: str,
    permissions: set[str],
    directory: CompanyDirectory,
    require_second_reviewer: bool,
    fault_hook: Callable[[Session], None] | None = None,
) -> ConfirmResult:
    session: Session = session_factory()
    try:
        contract = _load(session, contract_id)
        if CONFIRM_PERMISSION not in permissions:
            raise PermissionDenied(CONFIRM_PERMISSION)

        # Idempotent replay: a confirmed contract returns its existing snapshot, no second event.
        existing = existing_snapshot(session, contract_id)
        if contract.status == "confirmed" and existing is not None:
            return ConfirmResult(existing.id, created=False, status=contract.status,
                                 confirmed_by=contract.confirmed_by, outbox_event_id=None, replayed=True)

        if require_second_reviewer and contract.last_field_editor is not None and contract.last_field_editor == actor:
            raise SecondReviewerRequired(contract.last_field_editor)

        unmet = evaluate_preconditions(session, contract, directory)
        if unmet:
            raise ConfirmBlocked(unmet)

        member = resolve_member_company(session, contract, directory)
        company_id = contract.member_company_id or (member["candidates"][0]["id"] if member["state"] == "unique" else None)
        if company_id is None:
            raise ConfirmBlocked([Unmet("member_company_unresolved", "member company could not be resolved", ["uscc"])])

        records = desired_records(contract, company_id)
        common = {"org_id": contract.org_id, "site_id": contract.site_id, "created_by": actor}
        snapshot = ContractSnapshot(
            contract_id=contract.id,
            payload=snapshot_payload(contract),
            prompt_version=contract.prompt_version,
            **common,
        )
        session.add(snapshot)

        contract.status = "confirmed"
        contract.confirmed_by = actor
        contract.confirmed_at = datetime.now(timezone.utc)

        event = OutboxEvent(
            event_type="doc.contract.confirmed",
            aggregate_id=contract.id,
            payload={
                "contract_id": contract.id,
                "member_company_id": company_id,
                "prompt_version": contract.prompt_version,
            },
            **common,
        )
        session.add(event)

        membership = records["membership"]
        session.add(
            MembershipRecord(
                contract_id=contract.id,
                company_id=membership["company_id"],
                tier=str(membership["tier"]),
                seats=int(membership["seats"]),
                start_date=str(membership["start_date"]),
                end_date=str(membership["end_date"]),
                **common,
            )
        )
        transaction = records["transaction"]
        session.add(
            TransactionRecord(
                contract_id=contract.id,
                amount_cents=int(transaction["amount_cents"]),
                kind=transaction["kind"],
                due_date=str(transaction["due_date"]),
                **common,
            )
        )

        try:
            session.flush()
            if fault_hook is not None:
                fault_hook(session)  # a failure after every row was written but before commit
            session.commit()
        except IntegrityError:
            # Another confirm committed between our replay check and this insert: the unique
            # contract_id on doc_contract_snapshot refused the second row and this transaction
            # wrote nothing. Answer with the snapshot that won instead of failing the caller.
            session.rollback()
            winner = existing_snapshot(session, contract_id)
            if winner is None:
                raise
            contract = session.get(Contract, contract_id)
            return ConfirmResult(
                winner.id,
                created=False,
                status=contract.status if contract is not None else "confirmed",
                confirmed_by=contract.confirmed_by if contract is not None else actor,
                outbox_event_id=None,
                replayed=True,
            )
        return ConfirmResult(snapshot.id, created=True, status=contract.status,
                             confirmed_by=contract.confirmed_by, outbox_event_id=event.id, replayed=False)
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reject_contract(session_factory, contract_id: str, *, actor: str, permissions: set[str], reason: str) -> Contract:
    if CONFIRM_PERMISSION not in permissions:
        raise PermissionDenied(CONFIRM_PERMISSION)
    if not reason or not reason.strip():
        raise ValueError("reason is required")
    session: Session = session_factory()
    try:
        contract = _load(session, contract_id)
        if contract.status == "confirmed":
            raise AlreadyConfirmed(contract_id)
        if contract.status == "rejected":
            return contract
        contract.status = "rejected"
        contract.updated_at = datetime.now(timezone.utc)
        session.commit()
        return contract
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def preview(session: Session, contract_id: str, directory: CompanyDirectory) -> dict[str, Any]:
    contract = _load(session, contract_id)
    return build_preview(session, contract, directory)
