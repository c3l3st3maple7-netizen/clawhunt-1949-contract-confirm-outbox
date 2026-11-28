#!/usr/bin/env bash
# Regenerate every raw evidence file under deliver/ from a clean state.
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"
mkdir -p deliver

{
  echo "# environment"
  "$PY" -c "import sys, fastapi, sqlalchemy, alembic, pydantic, pytest, httpx2; print('python', sys.version); print('fastapi', fastapi.__version__); print('sqlalchemy', sqlalchemy.__version__); print('alembic', alembic.__version__); print('pydantic', pydantic.VERSION); print('pytest', pytest.__version__); print('httpx2', httpx2.__version__)"
  echo
  echo "# python -m pytest -v"
  "$PY" -m pytest -v -o addopts=''
} > deliver/pytest.log 2>&1

{
  echo "# alembic upgrade head on a fresh SQLite file (the migration the tests inspect)"
  rm -f /tmp/deliver-1949.db
  PYTHONPATH=. "$PY" -m alembic -x url="sqlite:////tmp/deliver-1949.db" upgrade head
  echo "exit=$?"
  "$PY" - <<'PYEOF'
import sqlite3
conn = sqlite3.connect("/tmp/deliver-1949.db")
tables = sorted(r[0] for r in conn.execute("select name from sqlite_master where type='table'"))
print("tables:", ", ".join(tables))
print("alembic_version:", [r[0] for r in conn.execute("select version_num from alembic_version")])
PYEOF
  echo
  echo "# alembic upgrade head --sql for PostgreSQL 16 (offline render: no server needed)"
  PYTHONPATH=. "$PY" -m alembic -x url="postgresql+psycopg://doc:doc@localhost:5432/doc" upgrade head --sql
} > deliver/alembic.log 2>&1

{
  echo "# python scripts/acceptance_demo.py"
  "$PY" scripts/acceptance_demo.py
} > deliver/acceptance.log 2>&1

{
  echo "# python scripts/export_openapi.py"
  "$PY" scripts/export_openapi.py
} > deliver/openapi.log 2>&1

echo "deliver/ regenerated:"; ls -l deliver/
