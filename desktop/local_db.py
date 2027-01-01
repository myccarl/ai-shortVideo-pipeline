"""One SQLite file in place of PostgreSQL, for a single user on their own computer.

The product video part only keeps its spending there (services/accounts/usage.py); jobs and
films are files. Calls are short, so a plain synchronous session behind the async interface
is enough and needs no extra driver.
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import BigInteger, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@compiles(JSONB, "sqlite")
@compiles(ARRAY, "sqlite")
def _json(_type, _compiler, **_kwargs):
    return "JSON"


@compiles(BigInteger, "sqlite")
def _integer(_type, _compiler, **_kwargs):
    return "INTEGER"  # SQLite only numbers rows by itself for this type


class _Session:
    def __init__(self, make) -> None:
        self._sync = make()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> bool:
        self._sync.close()
        return False

    def add(self, obj) -> None:
        self._sync.add(obj)

    async def execute(self, statement):
        return self._sync.execute(statement)

    async def get(self, entity, ident):
        return self._sync.get(entity, ident)

    async def flush(self) -> None:
        self._sync.flush()

    async def commit(self) -> None:
        self._sync.commit()

    async def rollback(self) -> None:
        self._sync.rollback()


def use_sqlite(path: Path):
    """Point the whole program at this file. Returns the engine."""
    import db.connection as connection
    from db.models import Base

    engine = create_engine(f"sqlite:///{path.as_posix()}", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    make = sessionmaker(engine, expire_on_commit=False)
    connection.get_session_factory = lambda: lambda: _Session(make)
    return engine
