from sqlalchemy import select

from app.models import Contract, ContractSnapshot, OutboxEvent

from conftest import CONFIRM_HEADERS, resolve_flagged, seed_contract


def test_reject_requires_a_reason(db, client):
    contract_id = seed_contract(db)
    response = client.post(f"/api/doc/contracts/{contract_id}/reject", json={}, headers=CONFIRM_HEADERS)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "reason_required"

    blank = client.post(f"/api/doc/contracts/{contract_id}/reject", json={"reason": "   "}, headers=CONFIRM_HEADERS)
    assert blank.status_code == 422


def test_reject_sets_status_and_writes_nothing_else(db, client):
    contract_id = seed_contract(db)
    response = client.post(
        f"/api/doc/contracts/{contract_id}/reject",
        json={"reason": "the renewal term does not match the signed annex"},
        headers=CONFIRM_HEADERS,
    )
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"

    session = db()
    contract = session.get(Contract, contract_id)
    assert contract.status == "rejected"
    assert session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all() == []
    assert session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == contract_id)).all() == []
    session.close()


def test_a_rejected_contract_cannot_be_confirmed(db, client):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    client.post(f"/api/doc/contracts/{contract_id}/reject", json={"reason": "amount differs"}, headers=CONFIRM_HEADERS)
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 422
    codes = {item["code"] for item in response.json()["detail"]["unmet"]}
    assert "status_not_review_pending" in codes


def test_reject_needs_the_permission(db, client):
    contract_id = seed_contract(db)
    response = client.post(
        f"/api/doc/contracts/{contract_id}/reject",
        json={"reason": "not mine"},
        headers={"X-Actor-Id": "someone", "X-Actor-Permissions": "doc.contract.read"},
    )
    assert response.status_code == 403
