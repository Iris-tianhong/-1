import os
from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row

@contextmanager
def connection():
    with psycopg.connect(os.environ['DATABASE_URL'], row_factory=dict_row, connect_timeout=5,
                         options='-c timezone=UTC -c statement_timeout=60000') as con:
        # Citus 14 always uses 2PC for coordinated writes; the old GUC was removed.
        yield con
