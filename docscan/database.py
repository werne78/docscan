"""SQLite persistence layer for DocScan documents and processing logs."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    source_path TEXT,
    original_filename TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    staged_original_path TEXT,
    staged_searchable_path TEXT,
    filed_path TEXT,
    ocr_text TEXT,
    page_count INTEGER DEFAULT 0,
    doc_date TEXT DEFAULT '',
    sender TEXT DEFAULT '',
    document_type TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    category TEXT DEFAULT '',
    language TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    confidence REAL DEFAULT 0.0,
    llm_reasoning TEXT DEFAULT '',
    review_reasons TEXT DEFAULT '',
    raw_llm_json TEXT DEFAULT '',
    error_message TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    filed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);
CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(file_hash);
CREATE INDEX IF NOT EXISTS idx_documents_updated ON documents(updated_at DESC);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_doc ON events(document_id);
"""


class Database:
    """Thread-safe SQLite database wrapper."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_document(
        self,
        *,
        original_filename: str,
        file_hash: str,
        source_path: str | None = None,
        staged_original_path: str | None = None,
        status: str = "queued",
    ) -> dict[str, Any]:
        doc_id = uuid.uuid4().hex
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO documents (
                    id, source_path, original_filename, file_hash, status,
                    staged_original_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (doc_id, source_path, original_filename, file_hash, status, staged_original_path, now, now),
            )
            self._conn.commit()
        return self.get_document(doc_id)  # type: ignore[return-value]

    def has_active_source(self, source_path: str, file_hash: str) -> bool:
        """Check whether this exact watch-folder file is already queued, processing, or awaiting review."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id FROM documents
                WHERE status IN ('queued', 'processing', 'needs_review')
                  AND (source_path = ? OR file_hash = ?)
                LIMIT 1
                """,
                (source_path, file_hash),
            ).fetchone()
            return row is not None

    def update_document(self, doc_id: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_document(doc_id)
        allowed = {
            "source_path",
            "original_filename",
            "file_hash",
            "status",
            "staged_original_path",
            "staged_searchable_path",
            "filed_path",
            "ocr_text",
            "page_count",
            "doc_date",
            "sender",
            "document_type",
            "subject",
            "category",
            "language",
            "summary",
            "confidence",
            "llm_reasoning",
            "review_reasons",
            "raw_llm_json",
            "error_message",
            "filed_at",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        if not filtered:
            return self.get_document(doc_id)
        filtered["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{k} = ?" for k in filtered)
        values = list(filtered.values()) + [doc_id]
        with self._lock:
            self._conn.execute(f"UPDATE documents SET {assignments} WHERE id = ?", values)
            self._conn.commit()
        return self.get_document(doc_id)

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            return dict(row) if row else None

    def list_documents(
        self,
        *,
        status: str | None = None,
        search: str | None = None,
        category: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if category:
            clauses.append("category = ?")
            params.append(category)
        if search:
            like = f"%{search.strip()}%"
            clauses.append(
                "(original_filename LIKE ? OR sender LIKE ? OR subject LIKE ? "
                "OR category LIKE ? OR summary LIKE ? OR ocr_text LIKE ? OR filed_path LIKE ?)"
            )
            params.extend([like] * 7)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, source_path, original_filename, file_hash, status,
                   staged_original_path, staged_searchable_path, filed_path,
                   page_count, doc_date, sender, document_type, subject,
                   category, language, summary, confidence, llm_reasoning,
                   review_reasons, error_message, created_at, updated_at, filed_at
            FROM documents
            {where}
            ORDER BY updated_at DESC
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def get_unfinished_ids(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM documents WHERE status IN ('queued', 'processing') ORDER BY created_at ASC"
            ).fetchall()
            return [r["id"] for r in rows]

    def get_stats(self) -> dict[str, int]:
        counts = {
            "total": 0,
            "queued": 0,
            "processing": 0,
            "needs_review": 0,
            "filed": 0,
            "failed": 0,
            "dismissed": 0,
        }
        with self._lock:
            rows = self._conn.execute("SELECT status, COUNT(*) as cnt FROM documents GROUP BY status").fetchall()
            for r in rows:
                status = r["status"]
                cnt = int(r["cnt"])
                if status in counts:
                    counts[status] = cnt
                counts["total"] += cnt
        return counts

    def add_event(self, level: str, message: str, document_id: str | None = None) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (document_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                (document_id, level, message, now),
            )
            self._conn.commit()

    def list_events(self, document_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if document_id:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE document_id = ? ORDER BY id DESC LIMIT ?",
                    (document_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
