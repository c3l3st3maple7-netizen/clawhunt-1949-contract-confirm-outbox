"""Guards around the confirm/reject pair that the acceptance criteria imply but do not spell out."""

from sqlalchemy import select

from app.models import Contract, ContractSnapshot, MembershipRecord, OutboxEvent, TransactionRecord

from conftest import CONFIRM_HEADERS, resolve_flagged, seed_contract


def test_a_confirmed_contract_cannot_be_rejected(db, client):
    """Rejecting after confirm would overwrite the status of a contract whose snapshot and records
    already exist, so it is a 409 and nothing changes."""
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    assert client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS).status_code == 200

    response = client.post(
        f"/api/doc/contracts/{contract_id}/reject",
        json={"reason": "changed my mind"},
        headers=CONFIRM_HEADERS,
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "contract_already_confirmed"

    session = db()
    contract = session.get(Contract, contract_id)
    assert contract.status == "confirmed"
    assert session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all()
    session.close()


def test_the_preview_writes_nothing(db, client):
    """What the reviewer sees before pressing confirm must not create records or events."""
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    body = client.get(f"/api/doc/contracts/{contract_id}/confirm-preview").json()
    assert body["membership"]["action"] == "create"

    session = db()
    assert session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all() == []
    assert session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == contract_id)).all() == []
    assert session.scalars(select(MembershipRecord).where(MembershipRecord.contract_id == contract_id)).all() == []
    assert session.scalars(select(TransactionRecord).where(TransactionRecord.contract_id == contract_id)).all() == []
    assert session.get(Contract, contract_id).status == "review_pending"
    session.close()
