from conftest import seed_contract, resolve_flagged, CONFIRM_HEADERS


def test_preview_shows_a_create_with_before_and_after(db, client):
    contract_id = seed_contract(db)
    response = client.get(f"/api/doc/contracts/{contract_id}/confirm-preview")
    assert response.status_code == 200
    preview = response.json()
    assert preview["status"] == "review_pending"
    assert preview["membership"]["action"] == "create"
    assert preview["membership"]["fields"]["tier"] == {"before": None, "after": "gold", "changed": True}
    assert preview["transaction"]["action"] == "create"
    assert preview["transaction"]["fields"]["amount_cents"]["after"] == 4800000
    assert preview["member_company"]["state"] == "unique"
    assert preview["member_company"]["resolved_company_id"] == "co-unique"  # assigned by the reviewer
    assert preview["member_company"]["needs"] == "nothing"


def test_preview_reports_an_unknown_credit_code(db, client):
    from app.models import ContractField

    contract_id = seed_contract(db)
    session = db()
    session.query(ContractField).filter_by(contract_id=contract_id, field_name="uscc").one().value = "91000000MA0000000X"
    session.commit()
    session.close()
    preview = client.get(f"/api/doc/contracts/{contract_id}/confirm-preview").json()
    assert preview["member_company"]["state"] == "none"
    assert preview["member_company"]["needs"] == "create_or_pick_manually"
    assert preview["member_company"]["candidates"] == []


def test_preview_after_confirm_shows_the_written_records(db, client):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id, new_value="4700000")
    assert client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS).status_code == 200
    preview = client.get(f"/api/doc/contracts/{contract_id}/confirm-preview").json()
    assert preview["status"] == "confirmed"
    assert preview["membership"]["action"] == "none"
    assert preview["membership"]["fields"]["company_id"] == {"before": "co-unique", "after": "co-unique", "changed": False}
    assert preview["transaction"]["fields"]["amount_cents"] == {"before": 4700000, "after": 4700000, "changed": False}


def test_preview_of_a_missing_contract_is_404(db, client):
    assert client.get("/api/doc/contracts/missing/confirm-preview").status_code == 404
