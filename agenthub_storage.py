"""SQLite connections with an explicit transaction and file-handle lifetime."""

import sqlite3


class ClosingConnection(sqlite3.Connection):
    """Preserve sqlite3's commit/rollback behavior, then release the handle."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect_sqlite(*args, **kwargs):
    return sqlite3.connect(*args, factory=ClosingConnection, **kwargs)
