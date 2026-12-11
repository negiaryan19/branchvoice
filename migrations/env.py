import os

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool


def run_online():
    engine = create_engine(os.environ["DATABASE_URL"], poolclass=NullPool)
    with engine.begin() as connection:
        context.configure(connection=connection)
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=os.environ["DATABASE_URL"], literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run_online()
