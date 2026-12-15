"""Explicit initialization for a new or disposable database."""
import os

from sqlalchemy import inspect

from auth import hash_password
from database import Base, SessionLocal, User, engine


def initialize_empty_database(admin_password=None):
    with engine.begin() as connection:
        if set(inspect(connection).get_table_names()) & Base.metadata.tables.keys():
            raise RuntimeError("Existing application tables require versioned migrations")
        Base.metadata.create_all(bind=connection)

    if admin_password:
        with SessionLocal.begin() as db:
            db.add(User(
                login="admin",
                password_hash=hash_password(admin_password),
                first_name="Администратор",
                role="admin",
            ))


if __name__ == "__main__":
    initialize_empty_database(os.environ.get("METRICS_BOOTSTRAP_ADMIN_PASSWORD"))
    print("Пустая база инициализирована.")
