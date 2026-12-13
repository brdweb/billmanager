"""Database connection pool behaviour after the server side drops a connection."""
from sqlalchemy import text

from models import db


def test_pooled_connection_killed_by_postgres_is_replaced(app):
    """A pooled connection whose backend was terminated must not fail the next query.

    A PostgreSQL restart terminates every backend; without a liveness check the
    pool hands the dead connection to the next request, which fails with
    OperationalError (AdminShutdown) and returns HTTP 500.
    """
    with app.app_context():
        engine = db.engine
        engine.dispose()

        victim = engine.connect()
        killer = engine.connect()
        try:
            victim_pid = victim.execute(text("SELECT pg_backend_pid()")).scalar_one()
            victim.close()  # back to the pool, still holding the doomed backend
            assert killer.execute(
                text("SELECT pg_terminate_backend(:pid)"), {"pid": victim_pid}
            ).scalar_one()
        finally:
            killer.close()

        # Two idle connections are pooled; the dead one is checked out first.
        first = engine.connect()
        second = engine.connect()
        try:
            assert first.execute(text("SELECT 1")).scalar_one() == 1
            assert second.execute(text("SELECT 1")).scalar_one() == 1
        finally:
            first.close()
            second.close()
            engine.dispose()
