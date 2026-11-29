import pytest
from sqlalchemy import select

from app.confirm import ConfirmBlocked, confirm_contract
from app.crm import CompanyDirectory
from app.models import Contract, ContractField, ContractSnapshot, MembershipRecord, OutboxEvent, TransactionRecord

from conftest import CONFIRM_HEADERS, DIRECTORY, add_problem, resolve_flagged, seed_contract


def test_unresolved_flagged_field_blocks_confirm_with_its_name(db, client):
    """AC1: a flagged field that is neither confirmed nor edited -> 422 listing that field."""
    contract_id = seed_contract(db)
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 422
    body = response.json()["detail"]
    assert body["code"] == "confirm_blocked"
    codes = {item["code"] for item in body["unmet"]}
    assert "flagged_fields_unresolved" in codes
    listed = next(item for item in body["unmet"] if item["code"] == "flagged_fields_unresolved")
    assert listed["fields"] == ["amount_cents"]


def test_confirmed_or_edited_flagged_field_unblocks(db, client):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id, new_value="4700000")
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 200, response.json()
    assert response.json()["status"] == "confirmed"


def test_block_level_problem_blocks_confirm(db, client):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    add_problem(db, contract_id, "date_range_invalid", "block", "end_date")
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 422
    unmet = response.json()["detail"]["unmet"]
    blocking = next(item for item in unmet if item["code"] == "blocking_validation")
    assert blocking["fields"] == ["end_date"]


def test_warning_level_problem_does_not_block(db, client):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    add_problem(db, contract_id, "low_confidence_company_name", "warn", "company_name")
    assert client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS).status_code == 200


def test_unmatched_credit_code_blocks_until_the_company_is_chosen(db, client):
    contract_id = seed_contract(db, member_company_id=None)
    resolve_flagged(db, contract_id)
    session = db()
    session.query(ContractField).filter_by(contract_id=contract_id, field_name="uscc").one().value = "91310000MA1FL0ZZ9Z"
    session.commit()
    session.close()
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 422
    unmet = {item["code"]: item for item in response.json()["detail"]["unmet"]}
    assert "member_company_unresolved" in unmet
    assert unmet["member_company_unresolved"]["fields"] == ["uscc"]


def test_unique_match_still_needs_the_reviewer_to_assign_the_company(db, client):
    contract_id = seed_contract(db, member_company_id=None)
    resolve_flagged(db, contract_id)
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 422
    unmet = {item["code"]: item for item in response.json()["detail"]["unmet"]}
    assert "the member company must be chosen" in unmet["member_company_unresolved"]["detail"]


def test_several_unmet_conditions_are_all_listed(db, client):
    contract_id = seed_contract(db)
    add_problem(db, contract_id, "amount_mismatch", "block", "amount_cents")
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 422
    codes = {item["code"] for item in response.json()["detail"]["unmet"]}
    assert {"flagged_fields_unresolved", "blocking_validation"} <= codes


def test_confirm_writes_snapshot_status_and_outbox_together(db, client):
    """AC2: snapshot, status change and outbox event all land in one commit."""
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id, new_value="4700000")

    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["created"] is True and body["replayed"] is False

    session = db()
    contract = session.get(Contract, contract_id)
    snapshot = session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).one()
    events = session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == contract_id)).all()
    membership = session.scalars(select(MembershipRecord).where(MembershipRecord.contract_id == contract_id)).one()
    transaction = session.scalars(select(TransactionRecord).where(TransactionRecord.contract_id == contract_id)).one()

    assert contract.status == "confirmed"
    assert contract.confirmed_by == CONFIRM_HEADERS["X-Actor-Id"]
    assert contract.confirmed_at is not None
    assert snapshot.id == body["snapshot_id"]
    assert snapshot.prompt_version == contract.prompt_version
    assert snapshot.payload["fields"]["amount_cents"]["value"] == "4700000"
    assert snapshot.payload["fields"]["amount_cents"]["state"] == "edited"
    assert snapshot.payload["fields"]["company_name"]["confidence"] == pytest.approx(0.97)
    assert [e.event_type for e in events] == ["doc.contract.confirmed"]
    assert events[0].payload["member_company_id"] == "co-unique"
    assert membership.company_id == "co-unique" and membership.tier == "gold" and membership.seats == 12
    assert transaction.amount_cents == 4700000
    session.close()


def test_a_failure_before_commit_leaves_nothing_behind(db):
    """AC2: simulate an exception after every row is written - none of the three may persist."""
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)

    def boom(session):
        raise RuntimeError("simulated failure between flush and commit")

    with pytest.raises(RuntimeError):
        confirm_contract(
            db,
            contract_id,
            actor="user-reviewer-1",
            permissions={"doc.contract.confirm"},
            directory=DIRECTORY,
            require_second_reviewer=False,
            fault_hook=boom,
        )

    session = db()
    contract = session.get(Contract, contract_id)
    assert contract.status == "review_pending"
    assert contract.confirmed_by is None and contract.confirmed_at is None
    assert session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all() == []
    assert session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == contract_id)).all() == []
    assert session.scalars(select(MembershipRecord).where(MembershipRecord.contract_id == contract_id)).all() == []
    assert session.scalars(select(TransactionRecord).where(TransactionRecord.contract_id == contract_id)).all() == []
    session.close()


def test_confirm_without_the_permission_is_403(db, client):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    response = client.post(
        f"/api/doc/contracts/{contract_id}/confirm",
        headers={"X-Actor-Id": "user-without-right", "X-Actor-Permissions": "doc.contract.read"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "permission_denied"


def test_last_field_editor_cannot_confirm_when_second_review_required(db, client, monkeypatch):
    """AC4: DOC_REQUIRE_SECOND_REVIEWER=true and actor == last field editor -> 403."""
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    session = db()
    session.get(Contract, contract_id).last_field_editor = "user-reviewer-1"
    session.commit()
    session.close()

    monkeypatch.setenv("DOC_REQUIRE_SECOND_REVIEWER", "true")
    blocked = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "second_reviewer_required"

    other = {"X-Actor-Id": "user-reviewer-2", "X-Actor-Permissions": "doc.contract.confirm"}
    allowed = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=other)
    assert allowed.status_code == 200
    assert allowed.json()["confirmed_by"] == "user-reviewer-2"


def test_same_editor_may_confirm_when_second_review_is_off(db, client, monkeypatch):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    session = db()
    session.get(Contract, contract_id).last_field_editor = "user-reviewer-1"
    session.commit()
    session.close()
    monkeypatch.setenv("DOC_REQUIRE_SECOND_REVIEWER", "false")
    assert client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS).status_code == 200


def test_confirm_twice_returns_the_same_snapshot_and_one_event(db, client):
    """AC3: repeated confirm is idempotent."""
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    first = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS).json()
    second = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS).json()
    assert first["snapshot_id"] == second["snapshot_id"]
    assert second["replayed"] is True and second["created"] is False

    session = db()
    snapshots = session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all()
    events = session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == contract_id)).all()
    assert len(snapshots) == 1 and len(events) == 1
    session.close()


def test_unknown_contract_is_404(db, client):
    assert client.post("/api/doc/contracts/nope/confirm", headers=CONFIRM_HEADERS).status_code == 404


def test_multiple_credit_code_hits_are_reported_as_multiple(db, client):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    session = db()
    from app.models import ContractField

    session.query(ContractField).filter_by(contract_id=contract_id, field_name="uscc").one().value = "91310000MA1FL0XX2B"
    session.commit()
    session.close()

    preview = client.get(f"/api/doc/contracts/{contract_id}/confirm-preview").json()
    assert preview["member_company"]["state"] == "multiple"
    assert preview["member_company"]["needs"] == "pick_one"
    assert len(preview["member_company"]["candidates"]) == 2


def test_a_concurrent_confirm_returns_the_snapshot_that_won(db, client, monkeypatch):
    """Two reviewers press confirm at once: the unique contract_id refuses the second row, and the
    caller gets the snapshot that committed instead of a 500. The other transaction's commit is
    simulated by a snapshot row that is already there while our replay read saw none."""
    import app.confirm as confirm_module

    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)

    session = db()
    winner = ContractSnapshot(
        contract_id=contract_id,
        payload={"contract_id": contract_id, "prompt_version": "doc-extract-3.2", "fields": {}},
        prompt_version="doc-extract-3.2",
    )
    session.add(winner)
    session.commit()
    winner_id = winner.id
    session.close()

    real = confirm_module.existing_snapshot
    reads = {"count": 0}

    def replay_check_reads_nothing_first(session, contract_id_arg):
        reads["count"] += 1
        if reads["count"] == 1:
            return None
        return real(session, contract_id_arg)

    monkeypatch.setattr(confirm_module, "existing_snapshot", replay_check_reads_nothing_first)

    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["snapshot_id"] == winner_id
    assert body["created"] is False and body["replayed"] is True

    session = db()
    snapshots = session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all()
    events = session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == contract_id)).all()
    assert len(snapshots) == 1
    assert events == []  # the losing transaction wrote no second event
    session.close()


def test_a_database_failure_on_the_http_path_leaves_nothing_behind(db, client):
    """AC2 on the real route, with no test hook in play: a database trigger aborts the outbox insert,
    so the request fails and the snapshot, status change, event and records are all rolled back.
    The trigger is what each database offers: RAISE(ABORT) on SQLite, a plpgsql trigger on
    PostgreSQL 16, so the same failure is exercised on the database the order names."""
    from sqlalchemy import text

    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)

    session = db()
    postgres = session.get_bind().dialect.name == "postgresql"
    if postgres:
        session.execute(text(
            "CREATE OR REPLACE FUNCTION doc_fail_outbox() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'outbox unavailable'; END; $$ LANGUAGE plpgsql"
        ))
        session.execute(text(
            "CREATE TRIGGER fail_outbox BEFORE INSERT ON doc_outbox "
            "FOR EACH ROW EXECUTE FUNCTION doc_fail_outbox()"
        ))
    else:
        session.execute(text(
            "CREATE TRIGGER fail_outbox BEFORE INSERT ON doc_outbox "
            "BEGIN SELECT RAISE(ABORT, 'outbox unavailable'); END;"
        ))
    session.commit()
    session.close()

    try:
        response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
        assert response.status_code == 500, response.text

        session = db()
        contract = session.get(Contract, contract_id)
        assert contract.status == "review_pending"
        assert contract.confirmed_by is None and contract.confirmed_at is None
        assert session.scalars(select(ContractSnapshot).where(ContractSnapshot.contract_id == contract_id)).all() == []
        assert session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == contract_id)).all() == []
        assert session.scalars(select(MembershipRecord).where(MembershipRecord.contract_id == contract_id)).all() == []
        assert session.scalars(select(TransactionRecord).where(TransactionRecord.contract_id == contract_id)).all() == []
        session.close()
    finally:
        session = db()
        if postgres:
            session.execute(text("DROP TRIGGER IF EXISTS fail_outbox ON doc_outbox"))
            session.execute(text("DROP FUNCTION IF EXISTS doc_fail_outbox()"))
        else:
            session.execute(text("DROP TRIGGER IF EXISTS fail_outbox"))
        session.commit()
        session.close()


def test_second_reviewer_flag_comes_from_the_environment(db, client, monkeypatch):
    monkeypatch.setenv("DOC_REQUIRE_SECOND_REVIEWER", "true")
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id)
    session = db()
    session.get(Contract, contract_id).last_field_editor = "user-reviewer-9"
    session.commit()
    session.close()
    assert client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS).status_code == 200
