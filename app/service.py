"""Confirmation rules: what the preview shows and what confirm refuses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .crm import CompanyDirectory
from .models import Contract, ContractField, ContractProblem, ContractSnapshot

REQUIRED_FIELDS = ("company_name", "uscc", "tier", "seats", "start_date", "end_date", "amount_cents")


@dataclass
class Unmet:
    code: str
    detail: str
    fields: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "detail": self.detail, "fields": list(self.fields)}


def field_map(contract: Contract) -> dict[str, ContractField]:
    return {f.field_name: f for f in contract.fields}


def resolve_member_company(session: Session, contract: Contract, directory: CompanyDirectory) -> dict[str, Any]:
    uscc_field = field_map(contract).get("uscc")
    hits = directory.find_by_uscc(uscc_field.value if uscc_field else None)
    state = directory.match_state(hits)
    return {
        "uscc": uscc_field.value if uscc_field else None,
        "state": state,
        "candidates": [{"id": c.id, "name": c.name, "membership_state": c.membership_state} for c in hits],
        "resolved_company_id": contract.member_company_id,
        "needs": {
            "unique": "nothing",
            "none": "create_or_pick_manually",
            "multiple": "pick_one",
        }[state],
    }


def desired_records(contract: Contract, company_id: str | None) -> dict[str, dict[str, Any]]:
    fields = field_map(contract)

    def value(name: str, default: Any = None) -> Any:
        field_row = fields.get(name)
        return field_row.value if field_row and field_row.value not in (None, "") else default

    return {
        "membership": {
            "company_id": company_id,
            "tier": value("tier"),
            "seats": int(value("seats", 1) or 1),
            "start_date": value("start_date"),
            "end_date": value("end_date"),
        },
        "transaction": {
            "amount_cents": int(value("amount_cents", 0) or 0),
            "kind": "membership_fee",
            "due_date": value("start_date"),
        },
    }


def build_preview(session: Session, contract: Contract, directory: CompanyDirectory) -> dict[str, Any]:
    member = resolve_member_company(session, contract, directory)
    company_id = contract.member_company_id or (member["candidates"][0]["id"] if member["state"] == "unique" else None)
    desired = desired_records(contract, company_id)

    from .models import MembershipRecord, TransactionRecord

    current_membership = session.scalars(
        select(MembershipRecord).where(MembershipRecord.contract_id == contract.id)
    ).first()
    current_transaction = session.scalars(
        select(TransactionRecord).where(TransactionRecord.contract_id == contract.id)
    ).first()

    return {
        "contract_id": contract.id,
        "status": contract.status,
        "member_company": member,
        "membership": _diff(
            {k: getattr(current_membership, k) for k in desired["membership"]} if current_membership else None,
            desired["membership"],
        ),
        "transaction": _diff(
            {k: getattr(current_transaction, k) for k in desired["transaction"]} if current_transaction else None,
            desired["transaction"],
        ),
    }


def _diff(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
    """Field-level before / after for every field, with a changed flag; a missing record is a create."""
    if before is None:
        return {"action": "create", "fields": {k: {"before": None, "after": v, "changed": True} for k, v in after.items()}}
    fields = {k: {"before": before.get(k), "after": v, "changed": before.get(k) != v} for k, v in after.items()}
    return {"action": "update" if any(f["changed"] for f in fields.values()) else "none", "fields": fields}


def evaluate_preconditions(session: Session, contract: Contract, directory: CompanyDirectory) -> list[Unmet]:
    """Everything confirm needs, each unmet item carrying the fields the reviewer must fix."""
    unmet: list[Unmet] = []
    if contract.status != "review_pending":
        unmet.append(Unmet("status_not_review_pending", f"contract status is {contract.status}", []))

    unresolved = [
        f.field_name for f in contract.fields if f.flagged and f.state not in ("confirmed", "edited")
    ]
    if unresolved:
        unmet.append(
            Unmet(
                "flagged_fields_unresolved",
                f"{len(unresolved)} flagged field(s) are neither confirmed nor edited",
                sorted(unresolved),
            )
        )

    blocking = session.scalars(
        select(ContractProblem).where(ContractProblem.contract_id == contract.id, ContractProblem.level == "block")
    ).all()
    if blocking:
        unmet.append(
            Unmet(
                "blocking_validation",
                f"{len(blocking)} block-level validation problem(s) remain",
                sorted({p.field_name or p.code for p in blocking}),
            )
        )

    member = resolve_member_company(session, contract, directory)
    if contract.member_company_id is None:
        unmet.append(
            Unmet(
                "member_company_unresolved",
                f"credit code match is {member['state']}; the member company must be chosen",
                ["uscc"],
            )
        )
    return unmet


def snapshot_payload(contract: Contract, unknown_fields: list[str] | None = None) -> dict[str, Any]:
    return {
        "contract_id": contract.id,
        "prompt_version": contract.prompt_version,
        "member_company_id": contract.member_company_id,
        "fields": {
            f.field_name: {
                "value": f.value,
                "confidence": f.confidence,
                "state": f.state,
                "flagged": f.flagged,
                "unknown": bool(unknown_fields and f.field_name in unknown_fields),
            }
            for f in contract.fields
        },
    }


def existing_snapshot(session: Session, contract_id: str) -> ContractSnapshot | None:
    return session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).first()
