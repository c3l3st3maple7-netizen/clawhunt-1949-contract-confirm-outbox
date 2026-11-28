#!/usr/bin/env python3
"""Run the four acceptance criteria against the app and print the raw answer of each step.

    python scripts/acceptance_demo.py

It uses a throwaway SQLite database, fictional companies and one fictional contract, so it needs no
network, no PostgreSQL and no CRM. Every block prints the HTTP status and the JSON body that the
workbench would receive; the last block of AC2 calls the service directly so it can inject the
failure between flush and commit (the HTTP route never fabricates one).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DOC_REQUIRE_SECOND_REVIEWER"] = "false"
os.environ["DOC_ALLOW_UNSIGNED_ACTOR_HEADERS"] = "true"  # local demo: no gateway in front
os.environ.pop("DOC_GATEWAY_SECRET", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import main as doc_main  # noqa: E402
from app.confirm import confirm_contract  # noqa: E402
from app.crm import Company, CompanyDirectory  # noqa: E402
from app.models import (  # noqa: E402
    Contract,
    ContractField,
    ContractProblem,
    ContractSnapshot,
    MembershipRecord,
    OutboxEvent,
    TransactionRecord,
)

DIRECTORY = CompanyDirectory(
    [
        Company(id="co-unique", name="Harbour Lane Ltd", uscc="91310000MA1FL0XX1A"),
        Company(id="co-twin-a", name="Riverside A", uscc="91310000MA1FL0XX2B"),
        Company(id="co-twin-b", name="Riverside B", uscc="91310000MA1FL0XX2B"),
    ]
)

FIELDS = {
    "company_name": ("Harbour Lane Ltd", 0.97, False),
    "uscc": ("91310000MA1FL0XX1A", 0.93, False),
    "tier": ("gold", 0.88, False),
    "seats": ("12", 0.81, False),
    "start_date": ("2026-12-01", 0.9, False),
    "end_date": ("2027-11-30", 0.9, False),
    "amount_cents": ("4800000", 0.62, True),
}

HEADERS = {"X-Actor-Id": "user-reviewer-1", "X-Actor-Permissions": "doc.contract.confirm"}


def show(title: str, value) -> None:
    print(f"\n$ {title}")
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def seed(session_factory, **overrides) -> str:
    overrides.setdefault("member_company_id", "co-unique")
    session = session_factory()
    contract = Contract(**overrides)
    session.add(contract)
    session.flush()
    for name, (value, confidence, flagged) in FIELDS.items():
        session.add(
            ContractField(
                contract_id=contract.id,
                field_name=name,
                value=value,
                confidence=confidence,
                flagged=flagged,
                state="extracted",
                requires_review=flagged,
            )
        )
    session.commit()
    contract_id = contract.id
    session.close()
    return contract_id


def resolve_flagged(session_factory, contract_id: str, new_value: str | None = None) -> None:
    session = session_factory()
    row = session.query(ContractField).filter(ContractField.contract_id == contract_id,
                                              ContractField.flagged.is_(True)).one()
    if new_value is None:
        row.state = "confirmed"
    else:
        row.value = new_value
        row.state = "edited"
    session.commit()
    session.close()


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="doc-ac-")
    doc_main.configure(f"sqlite:///{tmp}/doc.db", DIRECTORY)
    factory = doc_main.app.state.session_factory
    client = TestClient(doc_main.app, raise_server_exceptions=False)

    print("AC1  a flagged field that is neither confirmed nor edited -> 422 listing that field")
    contract_id = seed(factory)
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=HEADERS)
    print(f"HTTP {response.status_code}")
    show("POST /api/doc/contracts/{id}/confirm  (amount_cents still extracted, flagged)", response.json())
    codes = {item["code"] for item in response.json()["detail"]["unmet"]}
    listed = next(i for i in response.json()["detail"]["unmet"] if i["code"] == "flagged_fields_unresolved")
    ok_ac1 = response.status_code == 422 and listed["fields"] == ["amount_cents"]
    print(f"AC1 -> {'PASS' if ok_ac1 else 'FAIL'} (flagged_fields_unresolved lists {listed['fields']}, "
          f"other unmet codes: {sorted(codes - {'flagged_fields_unresolved'})})")

    print("\nAC2a one confirm writes the snapshot, the status change and the outbox event together")
    resolve_flagged(factory, contract_id, new_value="4700000")
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=HEADERS)
    print(f"HTTP {response.status_code}")
    show("POST /api/doc/contracts/{id}/confirm  (amount_cents edited)", response.json())
    session = factory()
    contract = session.get(Contract, contract_id)
    snapshot = session.query(ContractSnapshot).filter_by(contract_id=contract_id).one()
    events = session.query(OutboxEvent).filter_by(aggregate_id=contract_id).all()
    membership = session.query(MembershipRecord).filter_by(contract_id=contract_id).one()
    transaction = session.query(TransactionRecord).filter_by(contract_id=contract_id).one()
    print(f"doc_contract.status={contract.status} confirmed_by={contract.confirmed_by} "
          f"confirmed_at={contract.confirmed_at}")
    print(f"doc_contract_snapshot.prompt_version={snapshot.prompt_version} "
          f"payload.amount={snapshot.payload['fields']['amount_cents']['value']} "
          f"payload.confidence(company_name)={snapshot.payload['fields']['company_name']['confidence']}")
    print(f"doc_outbox event_type={[e.event_type for e in events]} payload={events[0].payload}")
    print(f"doc_membership_record company={membership.company_id} tier={membership.tier} seats={membership.seats} "
          f"{membership.start_date}..{membership.end_date}")
    print(f"doc_transaction_record amount_cents={transaction.amount_cents} kind={transaction.kind} "
          f"due_date={transaction.due_date}")
    session.close()
    ok_ac2a = contract.status == "confirmed" and len(events) == 1

    print("\nAC2b the same rows after a failure injected between flush and commit -> none of them persist")
    broken_id = seed(factory)
    resolve_flagged(factory, broken_id)

    def boom(session):
        raise RuntimeError("simulated failure between flush and commit")

    try:
        confirm_contract(factory, broken_id, actor="user-reviewer-1", permissions={"doc.contract.confirm"},
                         directory=DIRECTORY, require_second_reviewer=False, fault_hook=boom)
    except RuntimeError as exc:
        print(f"raised: {exc}")
    session = factory()
    state = {
        "doc_contract.status": session.get(Contract, broken_id).status,
        "doc_contract.confirmed_by": session.get(Contract, broken_id).confirmed_by,
        "doc_contract_snapshot rows": session.query(ContractSnapshot).filter_by(contract_id=broken_id).count(),
        "doc_outbox rows": session.query(OutboxEvent).filter_by(aggregate_id=broken_id).count(),
        "doc_membership_record rows": session.query(MembershipRecord).filter_by(contract_id=broken_id).count(),
        "doc_transaction_record rows": session.query(TransactionRecord).filter_by(contract_id=broken_id).count(),
    }
    session.close()
    show("rows in the database after the failed confirm", state)
    ok_ac2b = state["doc_contract.status"] == "review_pending" and sum(
        v for k, v in state.items() if k.endswith("rows")
    ) == 0
    print(f"AC2 -> {'PASS' if ok_ac2a and ok_ac2b else 'FAIL'}")

    print("\nAC2c the same guarantee on the real HTTP route: a database trigger aborts the outbox insert")
    trigger_id = seed(factory)
    resolve_flagged(factory, trigger_id)
    session = factory()
    session.execute(text(
        "CREATE TRIGGER fail_outbox BEFORE INSERT ON doc_outbox "
        "BEGIN SELECT RAISE(ABORT, 'outbox unavailable'); END;"
    ))
    session.commit()
    session.close()
    failed = client.post(f"/api/doc/contracts/{trigger_id}/confirm", headers=HEADERS)
    print(f"HTTP {failed.status_code}")
    session = factory()
    after = {
        "doc_contract.status": session.get(Contract, trigger_id).status,
        "doc_contract.confirmed_by": session.get(Contract, trigger_id).confirmed_by,
        "doc_contract_snapshot rows": session.query(ContractSnapshot).filter_by(contract_id=trigger_id).count(),
        "doc_outbox rows": session.query(OutboxEvent).filter_by(aggregate_id=trigger_id).count(),
        "doc_membership_record rows": session.query(MembershipRecord).filter_by(contract_id=trigger_id).count(),
        "doc_transaction_record rows": session.query(TransactionRecord).filter_by(contract_id=trigger_id).count(),
    }
    session.execute(text("DROP TRIGGER fail_outbox"))
    session.commit()
    session.close()
    show("rows in the database after the failed HTTP confirm", after)
    ok_ac2c = failed.status_code == 500 and after["doc_contract.status"] == "review_pending" and sum(
        v for k, v in after.items() if k.endswith("rows")
    ) == 0
    print(f"AC2c -> {'PASS' if ok_ac2c else 'FAIL'}")

    print("\nAC3  a second confirm returns the same snapshot_id and writes no second event")
    again = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=HEADERS)
    print(f"HTTP {again.status_code}")
    show("POST /api/doc/contracts/{id}/confirm  (second call)", again.json())
    session = factory()
    snapshot_rows = session.query(ContractSnapshot).filter_by(contract_id=contract_id).count()
    event_rows = session.query(OutboxEvent).filter_by(aggregate_id=contract_id).count()
    session.close()
    ok_ac3 = (
        again.json()["snapshot_id"] == snapshot.id
        and again.json()["replayed"] is True
        and snapshot_rows == 1
        and event_rows == 1
    )
    print(f"doc_contract_snapshot rows={snapshot_rows} doc_outbox rows={event_rows}")
    print(f"AC3 -> {'PASS' if ok_ac3 else 'FAIL'}")

    print("\nAC4  DOC_REQUIRE_SECOND_REVIEWER=true: the last field editor gets 403, another reviewer 200")
    dual_id = seed(factory)
    resolve_flagged(factory, dual_id)
    session = factory()
    session.get(Contract, dual_id).last_field_editor = "user-reviewer-1"
    session.commit()
    session.close()
    os.environ["DOC_REQUIRE_SECOND_REVIEWER"] = "true"
    blocked = client.post(f"/api/doc/contracts/{dual_id}/confirm", headers=HEADERS)
    print(f"HTTP {blocked.status_code}")
    show("POST confirm as the last field editor", blocked.json())
    allowed = client.post(
        f"/api/doc/contracts/{dual_id}/confirm",
        headers={"X-Actor-Id": "user-reviewer-2", "X-Actor-Permissions": "doc.contract.confirm"},
    )
    print(f"HTTP {allowed.status_code}")
    show("POST confirm as a different reviewer", allowed.json())
    os.environ["DOC_REQUIRE_SECOND_REVIEWER"] = "false"
    ok_ac4 = blocked.status_code == 403 and blocking_code(blocked) == "second_reviewer_required" and allowed.status_code == 200
    print(f"AC4 -> {'PASS' if ok_ac4 else 'FAIL'}")

    print("\nblock-level validation (422) and the member-company match states, for completeness")
    blocked_id = seed(factory)
    resolve_flagged(factory, blocked_id)
    session = factory()
    session.add(ContractProblem(contract_id=blocked_id, code="date_range_invalid", level="block", field_name="end_date"))
    session.commit()
    session.close()
    response = client.post(f"/api/doc/contracts/{blocked_id}/confirm", headers=HEADERS)
    print(f"block problem -> HTTP {response.status_code} {json.dumps(response.json()['detail'], ensure_ascii=False)}")
    no_company_id = seed(factory, member_company_id=None)
    resolve_flagged(factory, no_company_id)
    response = client.post(f"/api/doc/contracts/{no_company_id}/confirm", headers=HEADERS)
    print(f"member_company_id not chosen -> HTTP {response.status_code} "
          f"{json.dumps(response.json()['detail'], ensure_ascii=False)}")
    preview = client.get(f"/api/doc/contracts/{no_company_id}/confirm-preview").json()
    show("GET confirm-preview (match state, candidates, before/after)",
         {"member_company": preview["member_company"], "membership": preview["membership"]})

    passed = all([ok_ac1, ok_ac2a, ok_ac2b, ok_ac2c, ok_ac3, ok_ac4])
    print(f"\nRESULT: AC1 {'PASS' if ok_ac1 else 'FAIL'} / AC2a {'PASS' if ok_ac2a else 'FAIL'} / "
          f"AC2b {'PASS' if ok_ac2b else 'FAIL'} / AC2c {'PASS' if ok_ac2c else 'FAIL'} / "
          f"AC3 {'PASS' if ok_ac3 else 'FAIL'} / "
          f"AC4 {'PASS' if ok_ac4 else 'FAIL'}")
    return 0 if passed else 1


def blocking_code(response) -> str:
    return response.json()["detail"]["code"]


if __name__ == "__main__":
    raise SystemExit(main())
