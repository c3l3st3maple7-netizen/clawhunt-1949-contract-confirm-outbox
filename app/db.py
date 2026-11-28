"""SQLite engine + session for the contract confirmation service.

Production is PostgreSQL 16; nothing here depends on a Postgres-only feature except the
JSONB column, which SQLAlchemy maps to JSON on SQLite and to JSONB on PostgreSQL.
"""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def make_engine(path: str = "sqlite://"):
    return create_engine(path, future=True)


def make_session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def create_all(engine) -> None:
    from . import models  # noqa: F401  (register the tables)

    Base.metadata.create_all(engine)
