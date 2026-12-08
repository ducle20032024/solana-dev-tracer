"""Mở cache.db an toàn khi nhiều lựa chọn chạy cùng lúc (v15): chờ khoá 30 giây + WAL."""
from __future__ import annotations

import sqlite3
from pathlib import Path


def open_db(path, check_same_thread: bool = True) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=check_same_thread)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        if str(path) != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    return conn
