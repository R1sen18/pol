"""Database engine."""

import sqlalchemy

from polscan.config import get_settings


def get_engine(url: str | None = None) -> sqlalchemy.Engine:
    """Engine for `url` (default: the configured database); every session runs in UTC."""
    engine = sqlalchemy.create_engine(url or get_settings().database_url)

    @sqlalchemy.event.listens_for(engine, "connect")
    def _use_utc(dbapi_connection, _connection_record) -> None:
        # Days and hours are UTC days and hours (spec section 7.3). Without this, casts to date,
        # `date_trunc` and the datetimes psycopg returns follow the server's default time zone.
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET TIME ZONE 'UTC'")
        dbapi_connection.commit()

    return engine
