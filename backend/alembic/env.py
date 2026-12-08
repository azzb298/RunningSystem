from alembic import context
from app.config import Settings
from app.db import database_engine
from app.models import Base

config = context.config


def run(connection):
    context.configure(
        connection=connection, target_metadata=Base.metadata, compare_type=True
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Migrations require an explicit live PostgreSQL connection")
elif config.attributes.get("connection") is not None:
    run(config.attributes["connection"])
else:
    engine = database_engine(Settings().database_url)
    with engine.connect() as connection:
        run(connection)
    engine.dispose()
