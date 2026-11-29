#!/bin/sh
# PostgreSQL 16 verification for S5-DOC-023.
#
#   TEST_DATABASE_URL=postgresql+psycopg2://user:pass@host:5432/dbname sh scripts/verify_postgres.sh
#
# Runs, in order, against that one database:
#   1. alembic upgrade head      (creates the schema on an empty database)
#   2. alembic downgrade -1      (drops the objects the migration created)
#   3. alembic upgrade head      (re-creates them)
#   4. pytest over the whole suite with TEST_DATABASE_URL set
# Every command's raw output is written under deliver/ and printed at the end.
set -u

: "${TEST_DATABASE_URL:?set TEST_DATABASE_URL to a PostgreSQL 16 database, e.g. postgresql+psycopg2://user:pass@host:5432/dbname}"
export DOC_DATABASE_URL="$TEST_DATABASE_URL"
mkdir -p deliver
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

{
  echo "# PostgreSQL 16 verification — $STAMP"
  echo "# database: $(python3 -c "import os,re;print(re.sub(r'//[^@]*@','//***@',os.environ['TEST_DATABASE_URL']))")"
  python3 - <<'PY'
import os, sqlalchemy
from sqlalchemy import create_engine, text
engine = create_engine(os.environ["TEST_DATABASE_URL"], future=True)
with engine.connect() as c:
    print("server_version:", c.execute(text("show server_version")).scalar_one())
    print("sqlalchemy:", sqlalchemy.__version__)
PY
} > "deliver/postgres-server-$STAMP.log" 2>&1

echo "== alembic upgrade head"
alembic -x url="$TEST_DATABASE_URL" upgrade head > "deliver/postgres-alembic-upgrade-$STAMP.log" 2>&1
echo "exit=$?" | tee -a "deliver/postgres-alembic-upgrade-$STAMP.log"
echo "$ alembic current" >> "deliver/postgres-alembic-upgrade-$STAMP.log"
alembic -x url="$TEST_DATABASE_URL" current >> "deliver/postgres-alembic-upgrade-$STAMP.log" 2>&1
echo "== alembic downgrade -1"
alembic -x url="$TEST_DATABASE_URL" downgrade -1 > "deliver/postgres-alembic-downgrade-$STAMP.log" 2>&1
echo "exit=$?" | tee -a "deliver/postgres-alembic-downgrade-$STAMP.log"
echo "$ alembic current (empty = the database is at no revision)" >> "deliver/postgres-alembic-downgrade-$STAMP.log"
alembic -x url="$TEST_DATABASE_URL" current >> "deliver/postgres-alembic-downgrade-$STAMP.log" 2>&1
echo "== alembic upgrade head (second time)"
alembic -x url="$TEST_DATABASE_URL" upgrade head > "deliver/postgres-alembic-upgrade2-$STAMP.log" 2>&1
echo "exit=$?" | tee -a "deliver/postgres-alembic-upgrade2-$STAMP.log"
echo "$ alembic current" >> "deliver/postgres-alembic-upgrade2-$STAMP.log"
alembic -x url="$TEST_DATABASE_URL" current >> "deliver/postgres-alembic-upgrade2-$STAMP.log" 2>&1
echo "== pytest"
TEST_DATABASE_URL="$TEST_DATABASE_URL" python3 -m pytest -v > "deliver/postgres-pytest-$STAMP.log" 2>&1
echo "exit=$?"

echo
echo "logs:"
ls -1 deliver/postgres-*-"$STAMP".log
echo
tail -3 "deliver/postgres-pytest-$STAMP.log"
