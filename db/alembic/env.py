from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.core.config import settings
from db.base import Base
from db.models import conversation, itinerary, itinerary_run, research, trip  # Register model tables on Base.metadata.
from db.session import create_database_engine

target_metadata = Base.metadata


def run_online(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
elif (connection := context.config.attributes.get("connection")) is not None:
    run_online(connection)
else:
    engine = create_database_engine(settings.database_direct_url or settings.database_url)
    if engine is None:
        raise SystemExit("Set DATABASE_DIRECT_URL or DATABASE_URL before running migrations.")

    try:
        with engine.connect() as connection:
            run_online(connection)
    except SQLAlchemyError as exc:
        raise SystemExit(f"Database migration failed ({type(exc).__name__}).") from None
    finally:
        engine.dispose()
