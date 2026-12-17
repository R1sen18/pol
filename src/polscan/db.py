"""Database engine."""

import sqlalchemy

from polscan.config import get_settings


def get_engine(url: str | None = None) -> sqlalchemy.Engine:
    return sqlalchemy.create_engine(url or get_settings().database_url)
