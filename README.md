# S5-DOC-023 · Contract confirmation: preview, confirm, reject

The three endpoints that turn a reviewed contract into membership and transaction records, with the
field snapshot and the outbox event written in the same transaction as the status change.

Scope of this ticket: the 3 endpoints, the snapshot and outbox migration, the OpenAPI description,
pytest tests, and this README with the S2-CRM integration point. Fictional data only; no customer
name, no real person or company appears anywhere in the repository.

## Stack

Python 3.11+ (tested on 3.12.16) · FastAPI 0.165 · SQLAlchemy 2.1 · Alembic 1.20 · Pydantic 2.12 ·
PostgreSQL 16 in deployment (JSONB for the snapshot and the outbox payload), SQLite for the test run
(same JSON payloads, `JSON` instead of `JSONB`). No third-party SDK sends data anywhere; the app makes
no outbound call at all.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/doc/contracts/{id}/confirm-preview` | field-level before / after for the membership record and the transaction record, plus the member-company match (unique / none / multiple) |
| POST | `/api/doc/contracts/{id}/confirm` | writes status, snapshot, outbox event and the two records in one transaction; 422 with the unmet list when a precondition fails |
| POST | `/api/doc/contracts/{id}/reject` | reason required, status becomes `rejected`, nothing else written |

Identity and rights come from `X-Actor-Id` and `X-Actor-Permissions` (the gateway sets them from
S2-IAM). `doc.contract.confirm` is required for confirm and reject; authentication and the read
permission of the preview stay with the gateway, and the routes trust these two headers.

Every failure carries `{"detail": {"code": ..., ...}}` so the workbench can key off `code`:

| status | code | when |
| --- | --- | --- |
| 401 | `gateway_auth_not_configured` / `gateway_signature_required` / `gateway_signature_invalid` / `gateway_timestamp_stale` | no `DOC_GATEWAY_SECRET` and unsigned headers not explicitly allowed, or the actor headers are unsigned, stale or tampered |
| 403 | `permission_denied` | the caller lacks `doc.contract.confirm` |
| 403 | `second_reviewer_required` | `DOC_REQUIRE_SECOND_REVIEWER=true` and the caller is the last field editor |
| 404 | `contract_not_found` | unknown id, or `deleted_at` set |
| 409 | `contract_already_confirmed` | reject on a confirmed contract — the snapshot and records already exist |
| 422 | `confirm_blocked` | one or more preconditions unmet; `unmet` lists each one |
| 422 | `reason_required` | reject without a non-blank reason |

### Preconditions of confirm (each becomes one entry of the 422 `unmet` list)

| code | meaning | fields carried |
| --- | --- | --- |
| `status_not_review_pending` | contract is not awaiting review | - |
| `flagged_fields_unresolved` | the field is flagged **and** its state is still `extracted` (neither `confirmed` nor `edited`) — the rule is `field.flagged and field.state not in ("confirmed", "edited")`; a flagged field that was confirmed or edited does not block, and an unflagged field never does | the flagged field names |
| `blocking_validation` | a `block`-level validation problem remains (warnings do not block) | the field or code of each problem |
| `member_company_unresolved` | `member_company_id` not chosen (a unique credit-code hit still needs the reviewer to accept it) | `uscc` |

The list accumulates: three unmet conditions come back as three entries, so the workbench marks every
field at once instead of only the first.

### What confirm writes, in one transaction

1. `doc_contract_snapshot` — JSON payload with `prompt_version`, every field's `value`, `confidence`,
   `state` and `flagged`, and the chosen `member_company_id`.
2. `doc_contract.status = confirmed`, `confirmed_by`, `confirmed_at`.
3. `doc_outbox` — `doc.contract.confirmed` with the contract, the company and the prompt version.
4. `doc_membership_record` and `doc_transaction_record` derived from the confirmed fields.

Any failure before `commit` rolls all four back. `doc_contract_snapshot.contract_id` is unique, so a
second confirm cannot write a second snapshot: a repeated call returns the existing `snapshot_id` with
`replayed: true`, and a confirm that races another one loses on that unique row and answers with the
snapshot that won instead of a 500. On PostgreSQL the contract row is also read `FOR UPDATE`, so two
reviewers pressing confirm at the same moment are serialised before either writes.

## Running the suite on PostgreSQL 16

The deployment database is PostgreSQL 16. The suite runs on SQLite by default so a reviewer needs
nothing installed; point `TEST_DATABASE_URL` at a PostgreSQL 16 database to run the *same* suite on the
database the order names, including the checks that only exist there:

```bash
pip install -r requirements.txt
TEST_DATABASE_URL=postgresql+psycopg2://user:pass@host:5432/dbname sh scripts/verify_postgres.sh
```

The script runs `alembic upgrade head`, `alembic downgrade -1`, `alembic upgrade head` and then the whole
suite against that database, writing the raw output of every command to `deliver/postgres-*.log`. With
`TEST_DATABASE_URL` set, `conftest.py` migrates with Alembic and truncates the tables between tests instead
of creating a SQLite file.

`tests/test_postgres.py` holds the five checks that need a real server and skip without one:

1. `show server_version` starts with `16.`;
2. `doc_contract_snapshot.payload` and `doc_outbox_event.payload` are `jsonb` in `information_schema`;
3. a snapshot payload is read back with the JSONB operators by `prompt_version` and by a field's
   confidence;
4. two sessions confirming the same contract at once are serialised by the `FOR UPDATE` row lock and
   both receive the same snapshot, with exactly one outbox event;
5. a failure after the writes leaves no snapshot, no status change, no outbox event and no derived record.

Without `TEST_DATABASE_URL` the run is `32 passed, 5 skipped` — the skips are precisely these five.

## Layout

```
app/main.py       three routes, header handling, error codes, OpenAPI description
app/confirm.py    confirm / reject / preview services, the transactional write, the fault hook
app/service.py    field map, desired records, preview diff, preconditions, snapshot payload
app/models.py     contract, field, problem, snapshot, outbox, membership, transaction tables
app/crm.py        S2-CRM seam: lookup by unified social credit code -> unique / none / multiple
app/db.py         engine and session factory (DOC_DATABASE_URL)
migrations/       Alembic 0001_confirm (snapshot, outbox and their neighbours; JSONB on PostgreSQL)
docs/openapi.json the exported description of the three routes
scripts/          export_openapi.py, acceptance_demo.py, deliver.sh
tests/            37 pytest tests (+5 PostgreSQL checks that skip without TEST_DATABASE_URL)
deliver/          raw evidence: pytest.log, alembic.log, acceptance.log, openapi.log
```

## Run and test

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python -m pytest -q              # 37 passed
alembic upgrade head             # the doc_* tables (DOC_DATABASE_URL, else ./doc.db)
uvicorn app.main:app --port 8080 # http://127.0.0.1:8080/docs
# behind the gateway: DOC_GATEWAY_SECRET=... uvicorn app.main:app
# by hand, without a gateway: DOC_ALLOW_UNSIGNED_ACTOR_HEADERS=true uvicorn app.main:app
python scripts/acceptance_demo.py  # the four acceptance criteria, raw output
./scripts/deliver.sh               # regenerate deliver/*.log from a clean state
```

Environment variables (configuration and secrets only ever come from the environment):

| name | default | meaning |
| --- | --- | --- |
| `DOC_DATABASE_URL` | `sqlite://` (app), `sqlite:///./doc.db` (Alembic) | SQLAlchemy URL; e.g. `postgresql+psycopg://user:pass@host:5432/doc` |
| `DOC_REQUIRE_SECOND_REVIEWER` | `false` | `true` makes the last field editor unable to confirm |
| `DOC_GATEWAY_SECRET` | unset | the shared secret the gateway signs actor headers with: `X-Gateway-Signature = HMAC-SHA256(secret, "actor|permissions|timestamp")`, max 300 s old. **Required in deployment** — with no secret the service fails closed (401) rather than trusting the headers |
| `DOC_ALLOW_UNSIGNED_ACTOR_HEADERS` | `false` | local runs only: `true` accepts actor headers without a signature when no secret is configured (the test suite and `scripts/acceptance_demo.py` set it themselves) |

`requirements.txt` pins everything, including `alembic`, `pytest`, `uvicorn` and the PostgreSQL driver
`psycopg[binary]`, so the commands above work in an empty virtualenv. The test run needs no database,
no network and no CRM.

## Acceptance criteria → evidence

| # | criterion | test | raw evidence |
| --- | --- | --- | --- |
| 1 | an unprocessed flagged field makes confirm return 422 listing it | `test_unresolved_flagged_field_blocks_confirm_with_its_name` (422, `confirm_blocked`, `flagged_fields_unresolved` with `fields: ["amount_cents"]`); `test_confirmed_or_edited_flagged_field_unblocks`; `test_block_level_problem_blocks_confirm`; `test_warning_level_problem_does_not_block`; `test_several_unmet_conditions_are_all_listed` | `deliver/pytest.log`, `deliver/acceptance.log` AC1 |
| 2 | snapshot, status change and outbox event land in one transaction; a mid-way exception leaves none of them | `test_confirm_writes_snapshot_status_and_outbox_together`; `test_a_failure_before_commit_leaves_nothing_behind` (raises through the fault hook after every row was flushed; contract still `review_pending`, no snapshot, event, membership or transaction row); `test_a_database_failure_on_the_http_path_leaves_nothing_behind` (a SQLite trigger aborts the outbox INSERT on the real route: HTTP 500 and none of the rows persist) | `deliver/acceptance.log` AC2a / AC2b / AC2c |
| 3 | a repeated confirm returns the same snapshot_id | `test_confirm_twice_returns_the_same_snapshot_and_one_event` (equal ids, `replayed: true`, one snapshot row, one event); `test_a_concurrent_confirm_returns_the_snapshot_that_won` | `deliver/acceptance.log` AC3 |
| 4 | with dual review on, the last field editor gets 403 | `test_last_field_editor_cannot_confirm_when_second_review_required` (403 `second_reviewer_required`, then 200 for a different reviewer); `test_same_editor_may_confirm_when_second_review_is_off`; `test_second_reviewer_flag_comes_from_the_environment` | `deliver/acceptance.log` AC4 |

Also covered: the gateway handshake (`tests/test_gateway.py`: no secret and no escape hatch → 401 fail closed, unsigned / stale / tampered actor headers → 401, correctly signed → 200, the preview covered too), reject without a reason (422 `reason_required`), reject writes nothing else, a rejected
contract cannot be confirmed, a confirmed contract cannot be rejected (409), the preview writes
nothing, preview create / update / none and the three match states, the permission check on confirm
and reject, 404 for an unknown contract, and the migration: `test_migration_creates_the_snapshot_and_outbox_tables`
runs `alembic upgrade head` on a fresh file and inspects the created tables and columns,
`test_every_business_table_has_the_common_columns` checks the platform columns and the unique
snapshot per contract, and `test_postgres_render_uses_jsonb_for_both_payloads` renders the migration
for PostgreSQL offline and asserts both payload columns are `JSONB`.

## S2-CRM seam

`app/crm.py:CompanyDirectory.find_by_uscc(uscc)` returns the companies matching the credit code on the
contract; `match_state` turns that list into `unique` / `none` / `multiple`. It is the only call site
of the CRM — replace the stub with the S2-CRM call and the rest of the code is unchanged:

* `unique` — the reviewer still accepts the hit by setting `member_company_id`; the preview offers it
  as a candidate with `needs: "nothing"`.
* `none` — the reviewer creates a company in S2-CRM or picks one manually (`needs: "create_or_pick_manually"`).
* `multiple` — the reviewer picks one of the candidates (`needs: "pick_one"`).

Until `member_company_id` is set on the contract, confirm answers 422 `member_company_unresolved`.
S2-IAM is the other seam: the gateway resolves the actor and their rights and forwards
`X-Actor-Id` / `X-Actor-Permissions`. The service does not simply believe those headers: the gateway
signs `actor|permissions|timestamp` with HMAC-SHA256 (`DOC_GATEWAY_SECRET`, `X-Gateway-Signature`,
`X-Gateway-Timestamp`, 300 s window), and a request that bypasses the gateway cannot name another
reviewer or widen its permissions without the secret. With no secret configured the service answers
401 `gateway_auth_not_configured` instead of trusting the headers — a deployment that forgets the
configuration fails closed. Only an explicit local flag, `DOC_ALLOW_UNSIGNED_ACTOR_HEADERS=true`,
opens the unsigned path, and the test suite and demo script set it for themselves.

## Notes and deliberate choices

* **Ids.** Business ids are UUIDv4 values kept as 36-character strings (`String(36)`), so the SQLite
  test run and the PostgreSQL deployment share one schema and one code path. If the platform prefers
  the native `uuid` column type on PostgreSQL, the migration can cast them without touching the API.
* **Money** is integer cents everywhere (`amount_cents`); no float arithmetic.
* **Common columns.** Every table carries `id`, `org_id`, `site_id`, `created_at`, `created_by`,
  `updated_at` and `deleted_at`; the snapshot, the outbox event and the two records copy `org_id`,
  `site_id` and `created_by` from the contract and the confirming actor.
* **Soft delete**: `deleted_at` is on every business table and a soft-deleted contract answers 404.
* **The preview and confirm share one rule set** (`app/service.py`), so the preview cannot promise a
  confirmation that the rules would refuse; the preview never writes.
* **The fault hook** (`confirm_contract(..., fault_hook=...)`) exists so the rollback test can fail
  between flush and commit; no route or environment variable can trigger it in production.
* **Not in this ticket**: the outbox publisher that ships `doc.contract.confirmed` to the bus, the
  contract extraction and field validation that produce `doc_contract_field` / `doc_contract_problem`,
  and the workbench screens. Membership record revisioning beyond `revision = 1` belongs to the
  membership ticket.
