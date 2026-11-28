"""The three contract endpoints.

Every answer that is not a success carries ``{"detail": {"code": ..., ...}}`` so the workbench can
key off ``code`` and show the Chinese text on the front end.
"""

from __future__ import annotations

import os

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .confirm import (
    AlreadyConfirmed,
    ConfirmBlocked,
    NotFound,
    PermissionDenied,
    SecondReviewerRequired,
    confirm_contract,
    preview,
    reject_contract,
)
from .crm import CompanyDirectory
from .db import create_all, make_engine, make_session_factory

DESCRIPTION = """\
Contract confirmation for the document-automation module: preview what the confirmation will write,
confirm it in one transaction, or reject it with a reason.

Identity and rights arrive from S2-IAM through the gateway as ``X-Actor-Id`` and
``X-Actor-Permissions`` (comma separated). ``doc.contract.confirm`` is required for confirm and
reject; the gateway is responsible for authentication and for the read permission of the preview.
"""

app = FastAPI(title="Contract confirmation", version="1.0.0", description=DESCRIPTION)


class RejectRequest(BaseModel):
    reason: str | None = Field(
        default=None,
        description="Why the contract is rejected. Required: a blank or missing reason is a 422.",
        examples=["the renewal term does not match the signed annex"],
    )


def configure(database_url: str = "sqlite://", directory: CompanyDirectory | None = None) -> None:
    """Called at import time and by the tests with their own database and directory."""
    engine = make_engine(database_url)
    create_all(engine)
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.directory = directory or CompanyDirectory()


configure(os.environ.get("DOC_DATABASE_URL", "sqlite://"))


def _permissions(raw: str | None) -> set[str]:
    return {p.strip() for p in (raw or "").split(",") if p.strip()}


def _second_reviewer_required() -> bool:
    return os.environ.get("DOC_REQUIRE_SECOND_REVIEWER", "false").lower() in {"1", "true", "yes"}


def _error(status: int, code: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": {"code": code, **extra}})


COMMON_ERRORS = {
    403: {"description": "permission_denied (no doc.contract.confirm) or second_reviewer_required"},
    404: {"description": "contract_not_found (unknown id, or soft-deleted)"},
}


@app.get(
    "/api/doc/contracts/{contract_id}/confirm-preview",
    summary="Field-level diff of what confirm will write, plus the member-company match",
    response_description=(
        "membership / transaction: action create|update|none with a before, after and changed flag "
        "per field; member_company: state unique|none|multiple, its candidates and what the reviewer "
        "has to do (nothing, create_or_pick_manually, pick_one)."
    ),
    responses={404: COMMON_ERRORS[404]},
)
def confirm_preview(contract_id: str, request: Request):
    session = app.state.session_factory()
    try:
        return preview(session, contract_id, app.state.directory)
    except NotFound:
        return _error(404, "contract_not_found")
    finally:
        session.close()


@app.post(
    "/api/doc/contracts/{contract_id}/confirm",
    summary="Confirm: snapshot, status change, outbox event and the two records in one transaction",
    response_description=(
        "contract_id, snapshot_id, status, confirmed_by, created and replayed. Repeating the call on "
        "a confirmed contract returns the same snapshot_id with replayed=true and writes nothing."
    ),
    responses={
        **COMMON_ERRORS,
        422: {"description": "confirm_blocked: unmet is a list of {code, detail, fields} - one item per unmet precondition"},
    },
)
def confirm(
    contract_id: str,
    request: Request,
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
    x_actor_permissions: str | None = Header(default=None, alias="X-Actor-Permissions"),
):
    try:
        result = confirm_contract(
            app.state.session_factory,
            contract_id,
            actor=x_actor_id or "anonymous",
            permissions=_permissions(x_actor_permissions),
            directory=app.state.directory,
            require_second_reviewer=_second_reviewer_required(),
        )
    except NotFound:
        return _error(404, "contract_not_found")
    except PermissionDenied:
        return _error(403, "permission_denied", required="doc.contract.confirm")
    except SecondReviewerRequired:
        return _error(403, "second_reviewer_required", detail="the last field editor cannot confirm")
    except ConfirmBlocked as exc:
        return _error(422, "confirm_blocked", unmet=[u.as_dict() for u in exc.unmet])
    return {
        "contract_id": contract_id,
        "snapshot_id": result.snapshot_id,
        "status": result.status,
        "confirmed_by": result.confirmed_by,
        "created": result.created,
        "replayed": result.replayed,
        "outbox_event_id": result.outbox_event_id,
    }


@app.post(
    "/api/doc/contracts/{contract_id}/reject",
    summary="Reject with a reason: status becomes rejected and nothing else is written",
    response_description="contract_id, status (rejected) and the reason that was recorded.",
    responses={
        **COMMON_ERRORS,
        409: {"description": "contract_already_confirmed: a confirmed contract cannot be rejected"},
        422: {"description": "reason_required: reason missing or blank"},
    },
)
def reject(
    contract_id: str,
    payload: RejectRequest,
    request: Request,
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
    x_actor_permissions: str | None = Header(default=None, alias="X-Actor-Permissions"),
):
    if not payload.reason or not payload.reason.strip():
        return _error(422, "reason_required")
    try:
        contract = reject_contract(
            app.state.session_factory,
            contract_id,
            actor=x_actor_id or "anonymous",
            permissions=_permissions(x_actor_permissions),
            reason=payload.reason,
        )
    except NotFound:
        return _error(404, "contract_not_found")
    except PermissionDenied:
        return _error(403, "permission_denied", required="doc.contract.confirm")
    except AlreadyConfirmed:
        return _error(409, "contract_already_confirmed")
    return {"contract_id": contract.id, "status": contract.status, "reason": payload.reason}
