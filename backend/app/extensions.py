"""Shared extension instances (mirrors HomeHoard's hardened setup)."""
import sqlite3

from flask_sqlalchemy import SQLAlchemy
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


db = SQLAlchemy(model_class=Base)
limiter = Limiter(key_func=get_remote_address, default_limits=[])


def begin_write() -> None:
    """Call before a savepoint. On SQLite one that opens the transaction COMMITS when it is
    released, so what it wrote would outlive a refusal further on. This changes nothing."""
    if db.engine.dialect.name == "sqlite":
        db.session.execute(text("UPDATE groups SET id = id WHERE 0"))


def read_again(model, key):
    """The row as it is now, locked until the commit, or None. For a change that depends on
    what is stored: what was saved since it was first read must not be written over."""
    db.session.flush()
    begin_write()                       # the lock on SQLite
    return db.session.get(model, key, populate_existing=True, with_for_update=True)


def one_at_a_time(model, key) -> None:
    """Hold this row until the commit. For a check over rows that do not exist yet, where
    two requests could both find nothing and both write."""
    begin_write()
    db.session.query(model.id).filter_by(id=key).with_for_update().first()


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    if isinstance(dbapi_conn, sqlite3.Connection):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()
