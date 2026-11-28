import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app import main as doc_main  # noqa: E402
from app.crm import Company, CompanyDirectory  # noqa: E402
from app.models import Contract, ContractField, ContractProblem  # noqa: E402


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


@pytest.fixture
def db(tmp_path):
    doc_main.configure(f"sqlite:///{tmp_path / 'doc.db'}", DIRECTORY)
    return doc_main.app.state.session_factory


def seed_contract(session_factory, **overrides) -> str:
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
    field_row = (
        session.query(ContractField)
        .filter(ContractField.contract_id == contract_id, ContractField.flagged.is_(True))
        .one()
    )
    if new_value is not None:
        field_row.value = new_value
        field_row.state = "edited"
    else:
        field_row.state = "confirmed"
    session.commit()
    session.close()


def add_problem(session_factory, contract_id: str, code: str, level: str = "block", field_name: str | None = None) -> None:
    session = session_factory()
    session.add(ContractProblem(contract_id=contract_id, code=code, level=level, field_name=field_name))
    session.commit()
    session.close()


@pytest.fixture
def client(db):
    with TestClient(doc_main.app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _allow_unsigned_actor_headers(monkeypatch):
    """These tests exercise the business rules, not the gateway handshake: an unsigned local run is
    allowed explicitly here, exactly as a developer allows it with DOC_ALLOW_UNSIGNED_ACTOR_HEADERS.
    tests/test_gateway.py sets DOC_GATEWAY_SECRET on top of this to test the signed path."""
    monkeypatch.setenv("DOC_ALLOW_UNSIGNED_ACTOR_HEADERS", "true")
    monkeypatch.delenv("DOC_GATEWAY_SECRET", raising=False)


CONFIRM_HEADERS = {
    "X-Actor-Id": "user-reviewer-1",
    "X-Actor-Permissions": "doc.contract.confirm",
}
