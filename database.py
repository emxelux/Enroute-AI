import os
from functools import lru_cache
from typing import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session

load_dotenv()


class Base(DeclarativeBase):
    pass


def _raw_database_url() -> str:
    value = os.getenv("DATABASE_URL")
    if not value:
        raise RuntimeError("DATABASE_URL must be configured.")
    if value.startswith("postgres://"):
        return "postgresql://" + value[len("postgres://"):]
    return value


def get_sqlalchemy_url() -> str:
    value = _raw_database_url()
    if value.startswith("postgresql+psycopg://"):
        return value
    if value.startswith("postgresql://"):
        return "postgresql+psycopg://" + value[len("postgresql://"):]
    raise ValueError("DATABASE_URL must use PostgreSQL.")


def get_checkpointer_url() -> str:
    value = get_sqlalchemy_url()
    return "postgresql://" + value[len("postgresql+psycopg://"):]


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return create_engine(get_sqlalchemy_url(), pool_pre_ping=True)


def get_db() -> Generator[Session, None, None]:
    with Session(get_engine()) as session:
        yield session
