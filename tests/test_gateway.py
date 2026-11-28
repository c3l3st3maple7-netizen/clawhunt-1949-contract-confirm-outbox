"""The optional gateway signature (DOC_GATEWAY_SECRET): defence in depth behind S2-IAM."""

import hashlib
import hmac
import time

from sqlalchemy import select

from app.models import Contract, ContractSnapshot

from conftest import CONFIRM_HEADERS, resolve_flagged, seed_contract

SECRET = "test-gateway-secret"


def signed(actor: str, permissions: str, issued_at: int | None = None) -> dict[str, str]:
    issued_at = int(time.time()) if issued_at is None else issued_at
    digest = hmac.new(SECRET.encode(), f"{actor}|{permissions}|{issued_at}".encode(), hashlib.sha256).hexdigest()
    return {
        "X-Actor-Id": actor,
        "X-Actor-Permissions": permissions,
        "X-Gateway-Timestamp": str(issued_at),
        "X-Gateway-Signature": digest,
    }


def test_without_a_secret_and_without_the_escape_hatch_the_service_fails_closed(db, client, monkeypatch):
    """A deployment that forgot DOC_GATEWAY_SECRET must not silently believe the actor headers."""
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    monkeypatch.delenv("DOC_GATEWAY_SECRET", raising=False)
    monkeypatch.delenv("DOC_ALLOW_UNSIGNED_ACTOR_HEADERS", raising=False)

    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "gateway_auth_not_configured"


def test_unsigned_actor_headers_are_refused_when_a_secret_is_set(db, client, monkeypatch):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    monkeypatch.setenv("DOC_GATEWAY_SECRET", SECRET)

    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "gateway_signature_required"

    session = db()
    assert session.get(Contract, contract_id).status == "review_pending"
    assert session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all() == []
    session.close()


def test_a_correctly_signed_request_is_accepted(db, client, monkeypatch):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    monkeypatch.setenv("DOC_GATEWAY_SECRET", SECRET)

    response = client.post(
        f"/api/doc/contracts/{contract_id}/confirm",
        headers=signed("user-reviewer-1", "doc.contract.confirm"),
    )
    assert response.status_code == 200, response.json()
    assert response.json()["confirmed_by"] == "user-reviewer-1"


def test_a_stale_timestamp_is_refused(db, client, monkeypatch):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    monkeypatch.setenv("DOC_GATEWAY_SECRET", SECRET)

    response = client.post(
        f"/api/doc/contracts/{contract_id}/confirm",
        headers=signed("user-reviewer-1", "doc.contract.confirm", issued_at=int(time.time()) - 3600),
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "gateway_timestamp_stale"


def test_a_tampered_permission_list_breaks_the_signature(db, client, monkeypatch):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    monkeypatch.setenv("DOC_GATEWAY_SECRET", SECRET)

    headers = signed("user-reviewer-1", "doc.contract.read")
    headers["X-Actor-Permissions"] = "doc.contract.confirm"  # widened after signing
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=headers)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "gateway_signature_invalid"


def test_the_preview_is_covered_by_the_same_signature(db, client, monkeypatch):
    contract_id = seed_contract(db)
    monkeypatch.setenv("DOC_GATEWAY_SECRET", SECRET)
    assert client.get(f"/api/doc/contracts/{contract_id}/confirm-preview").status_code == 401
    allowed = client.get(f"/api/doc/contracts/{contract_id}/confirm-preview",
                         headers=signed("user-reader", "doc.contract.read"))
    assert allowed.status_code == 200
    assert allowed.json()["membership"]["action"] == "create"
