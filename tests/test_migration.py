import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parent.parent

TABLES = (
    "doc_contract",
    "doc_contract_field",
    "doc_contract_problem",
    "doc_contract_snapshot",
    "doc_outbox",
    "doc_membership_record",
    "doc_transaction_record",
)

# The platform convention for every business table.
COMMON_COLUMNS = {"id", "org_id", "site_id", "created_at", "created_by", "updated_at", "deleted_at"}


def _alembic(*args: str, url: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-x", f"url={url}", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )


def test_migration_creates_the_snapshot_and_outbox_tables(tmp_path):
    """The snapshot table, the outbox table and their neighbours come from Alembic, not create_all."""
    db_path = tmp_path / "migrated.db"
    result = _alembic("upgrade", "head", url=f"sqlite:///{db_path}")
    assert result.returncode == 0, result.stderr

    engine = create_engine(f"sqlite:///{db_path}")
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert set(TABLES) <= tables
    columns = {c["name"] for c in inspector.get_columns("doc_contract_snapshot")}
    assert {"contract_id", "payload", "prompt_version", "created_at"} <= columns
    outbox_columns = {c["name"] for c in inspector.get_columns("doc_outbox")}
    assert {"event_type", "aggregate_id", "payload", "published_at"} <= outbox_columns
    engine.dispose()


def test_every_business_table_has_the_common_columns(tmp_path):
    """id / org_id / site_id / created_at / created_by / updated_at / deleted_at on all of them."""
    db_path = tmp_path / "columns.db"
    result = _alembic("upgrade", "head", url=f"sqlite:///{db_path}")
    assert result.returncode == 0, result.stderr

    engine = create_engine(f"sqlite:///{db_path}")
    inspector = inspect(engine)
    for table in TABLES:
        columns = {c["name"] for c in inspector.get_columns(table)}
        assert COMMON_COLUMNS <= columns, f"{table} is missing {COMMON_COLUMNS - columns}"
    # the snapshot can only be written once per contract
    unique = {tuple(u["column_names"]) for u in inspector.get_unique_constraints("doc_contract_snapshot")}
    assert ("contract_id",) in unique
    engine.dispose()


def test_postgres_render_uses_jsonb_for_both_payloads():
    """The deployment is PostgreSQL 16: the offline render proves the payload columns are JSONB."""
    result = _alembic("upgrade", "head", "--sql", url="postgresql+psycopg://doc:doc@localhost:5432/doc")
    assert result.returncode == 0, result.stderr
    sql = result.stdout
    assert sql.count("payload JSONB NOT NULL") == 2
    assert "payload JSON" not in sql.replace("payload JSONB", "")
