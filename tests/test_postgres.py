"""PostgreSQL 16 checks — the database the order names.

Run the whole suite against a server with ``scripts/verify_postgres.sh``; these tests are skipped when
``TEST_DATABASE_URL`` is not set, so a reviewer without a server still gets a green run and can see
exactly which checks wait for one.

What they prove, and why each one needs a real server rather than SQLite:

* the snapshot and outbox payload columns are really ``jsonb`` in the migrated schema, not a JSON
  column that only renders as JSONB in an offline script;
* a snapshot payload can be read back by ``prompt_version`` and by a field's confidence through the
  JSONB operators, which nothing exercises on SQLite;
* two sessions that confirm the same contract are serialised by the row lock: the second waits, then
  returns the snapshot the first one wrote instead of creating a second event;
* a failure inside the transaction leaves no snapshot, no status change and no outbox event.
"""

from __future__ import annotations

import os
import threading
import time

import pytest
from sqlalchemy import text

from app.confirm import confirm_contract
from app.models import Contract, OutboxEvent, ContractSnapshot
from conftest import CONFIRM_HEADERS, DIRECTORY, resolve_flagged, seed_contract

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="set TEST_DATABASE_URL to a PostgreSQL 16 server to run the PostgreSQL checks",
)


def test_the_migrated_payload_columns_are_jsonb(postgres_engine):
    with postgres_engine.connect() as connection:
        rows = connection.execute(
            text(
                "select table_name, column_name, data_type from information_schema.columns "
                "where table_schema = 'public' and table_name in ('doc_contract_snapshot', 'doc_outbox') "
                "and column_name = 'payload' order by table_name"
            )
        ).fetchall()
    assert [(row[0], row[2]) for row in rows] == [
        ("doc_contract_snapshot", "jsonb"),
        ("doc_outbox", "jsonb"),
    ]


def test_the_schema_was_built_by_the_alembic_migration(postgres_engine):
    """The tables come from Alembic, not from create_all: the version stamp is 0001_confirm."""
    with postgres_engine.connect() as connection:
        version = connection.execute(text("select version_num from alembic_version")).scalar_one()
        tables = {
            row[0]
            for row in connection.execute(
                text(
                    "select table_name from information_schema.tables "
                    "where table_schema = 'public' and table_name like 'doc\\_%'"
                )
            ).fetchall()
        }
    assert version == "0001_confirm"
    assert tables == {
        "doc_contract",
        "doc_contract_field",
        "doc_contract_problem",
        "doc_contract_snapshot",
        "doc_outbox",
        "doc_membership_record",
        "doc_transaction_record",
    }


def test_the_server_is_postgresql_16(postgres_engine):
    with postgres_engine.connect() as connection:
        version = connection.execute(text("show server_version")).scalar_one()
    assert version.startswith("16."), version


def test_a_snapshot_payload_is_readable_by_prompt_version_and_confidence(db, client):
    contract_id = seed_contract(db, prompt_version="prompt-2026-11-a")
    resolve_flagged(db, contract_id, "4800000")
    response = client.post(f"/api/doc/contracts/{contract_id}/confirm", headers=CONFIRM_HEADERS)
    assert response.status_code == 200, response.text

    with db() as session:
        row = session.execute(
            text(
                "select payload->>'prompt_version' as prompt_version, "
                "(payload->'fields'->'amount_cents'->>'confidence')::float as confidence, "
                "jsonb_typeof(payload) as payload_type, "
                "jsonb_typeof(payload->'fields') as fields_type "
                "from doc_contract_snapshot where prompt_version = :version"
            ),
            {"version": "prompt-2026-11-a"},
        ).one()
    assert row[0] == "prompt-2026-11-a"
    assert row[2] == "object" and row[3] == "object"
    assert 0.0 <= row[1] <= 1.0


def test_two_sessions_confirming_at_once_are_serialised_by_the_row_lock(db):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id, "4800000")
    results: list[str] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(actor: str) -> None:
        try:
            barrier.wait(timeout=10)
            outcome = confirm_contract(
                db,
                contract_id,
                actor=actor,
                permissions={"doc.contract.confirm"},
                directory=DIRECTORY,
                require_second_reviewer=False,
            )
            results.append(outcome.snapshot_id)
        except BaseException as error:  # pragma: no cover - surfaced through the assertion
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(f"reviewer-{index}",)) for index in range(2)]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    elapsed = time.perf_counter() - started

    assert not errors, errors
    assert len(results) == 2
    assert results[0] == results[1], "both callers must receive the same snapshot"
    with db() as session:
        snapshots = session.execute(text("select count(*) from doc_contract_snapshot")).scalar_one()
        events = session.execute(text("select count(*) from doc_outbox")).scalar_one()
    assert snapshots == 1
    assert events == 1
    assert elapsed < 30


def test_a_failure_after_the_snapshot_leaves_nothing_behind(db):
    contract_id = seed_contract(db)
    resolve_flagged(db, contract_id, "4800000")

    from app import confirm as confirm_module

    def explode(session) -> None:
        raise RuntimeError("simulated failure after the writes")

    with pytest.raises(RuntimeError):
        confirm_module.confirm_contract(
            db,
            contract_id,
            actor="reviewer-1",
            permissions={"doc.contract.confirm"},
            directory=DIRECTORY,
            require_second_reviewer=False,
            fault_hook=explode,
        )
    with db() as session:
        status = session.execute(text("select status from doc_contract where id = :id"), {"id": contract_id}).scalar_one()
        snapshots = session.execute(text("select count(*) from doc_contract_snapshot")).scalar_one()
        events = session.execute(text("select count(*) from doc_outbox")).scalar_one()
        memberships = session.execute(text("select count(*) from doc_membership_record")).scalar_one()
    assert status == "review_pending"
    assert snapshots == 0
    assert events == 0
    assert memberships == 0
