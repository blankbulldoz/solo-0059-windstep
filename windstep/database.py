from contextlib import contextmanager
from pathlib import Path
import sqlite3
from .schema import SCHEMA, migrate


class Database:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.session(True) as conn:
            for statement in SCHEMA.strip().split(';'):
                if statement.strip():
                    conn.execute(statement)
            migrate(conn)

    @contextmanager
    def session(self, write=False):
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys = ON')
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
