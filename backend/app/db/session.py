from collections.abc import Iterator

import psycopg
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import settings
from backend.app.core.exceptions import DatabaseUnavailableError


def create_database_engine(database_url: SecretStr | None) -> Engine | None:
    if database_url is None:
        return None

    try:
        url = make_url(database_url.get_secret_value())
        if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
            raise ValueError
        url = url.set(drivername="postgresql+psycopg")
    except (ArgumentError, ValueError):
        raise RuntimeError("Database connection settings must contain a valid PostgreSQL URL.") from None

    connect_parameters = url.translate_connect_args(username="user", database="dbname")
    connect_parameters.update(url.query)
    connect_parameters.setdefault("sslmode", "require")
    connect_parameters.setdefault("connect_timeout", "5")

    def connect() -> psycopg.Connection:
        try:
            return psycopg.connect(**connect_parameters)
        except psycopg.Error:
            raise psycopg.OperationalError("Database connection failed.") from None

    return create_engine(
        url,
        creator=connect,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=1,
        pool_timeout=5,
        hide_parameters=True,
    )


engine = create_database_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    if engine is None:
        raise DatabaseUnavailableError

    with SessionLocal() as session:
        yield session
