"""Notes in SQLite."""

import sqlite3


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, title TEXT, body TEXT, created TEXT)")
    return conn


def add(conn: sqlite3.Connection, title: str, body: str, created: str) -> int:
    row = conn.execute("INSERT INTO notes (title, body, created) VALUES (?, ?, ?)", (title, body, created))
    return row.lastrowid
