from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from . import config

if config.DATABASE_URL.startswith("sqlite"):
    _kwargs = {"check_same_thread": False}
else:
    # Neon's pooler runs PgBouncer; turning off server-side prepared statements keeps psycopg safe behind it.
    _kwargs = {"prepare_threshold": None}
engine = create_engine(config.DATABASE_URL, connect_args=_kwargs, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


@contextmanager
def session_scope():
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()
