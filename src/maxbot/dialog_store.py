"""Черновик диалога. Живёт отдельно от базы сайта: там нет шагов чата."""

from __future__ import annotations

import json
import sqlite3


class DialogStore:
    def __init__(self, path: str) -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS dialog_state ("
            "max_id TEXT PRIMARY KEY, step TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        self._conn.commit()

    def get(self, max_id: str) -> tuple[str, dict]:
        row = self._conn.execute(
            "SELECT step, payload FROM dialog_state WHERE max_id = ?",
            (str(max_id),),
        ).fetchone()
        if row is None:
            return "consent", {}
        return row[0], json.loads(row[1] or "{}")

    def put(self, max_id: str, step: str, payload: dict) -> None:
        self._conn.execute(
            "INSERT INTO dialog_state (max_id, step, payload) VALUES (?, ?, ?) "
            "ON CONFLICT(max_id) DO UPDATE SET step = excluded.step, payload = excluded.payload",
            (str(max_id), step, json.dumps(payload, ensure_ascii=False)),
        )
        self._conn.commit()
