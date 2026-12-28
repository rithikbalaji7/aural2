"""Messaging operations lifecycle management and deduplication."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from aural.db import Database, utc_now_iso

logger = logging.getLogger("aural.operations.operations_manager")


class OperationsManager:
    """Creates, deduplicates, approves, and records execution of messaging operations."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create_operation_for_message(self, message_id: str) -> tuple[dict[str, Any], bool]:
        """Create an operation for a message if no duplicate exists.

        Returns (operation_dict, created_new).
        """
        now = utc_now_iso()
        with self.db.connect() as conn:
            msg = conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
            if not msg:
                raise KeyError(f"Unknown message_id: {message_id}")

            person = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (msg["person_id"],)
            ).fetchone()
            if not person:
                raise KeyError(f"Unknown person_id: {msg['person_id']}")

            existing = conn.execute(
                """
                SELECT * FROM operations
                WHERE person_id = ?
                  AND (message_id = ? OR (linkedin_url = ? AND message_content = ?))
                  AND status != 'cancelled'
                ORDER BY operation_id DESC
                LIMIT 1
                """,
                (
                    person["person_id"],
                    msg["message_id"],
                    msg["linkedin_url"],
                    msg["message_content"],
                ),
            ).fetchone()
            if existing:
                return dict(existing), False

            op_status = (
                "approved" if msg["approval_status"] == "approved" else "pending_approval"
            )
            operation_id = self.db.next_id(conn, "operations", "operation_id", "OP-")
            conn.execute(
                """
                INSERT INTO operations (
                    operation_id, person_id, person_name, linkedin_url,
                    message_id, message_content, status, created_at, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '')
                """,
                (
                    operation_id,
                    person["person_id"],
                    person["name"],
                    msg["linkedin_url"],
                    msg["message_id"],
                    msg["message_content"],
                    op_status,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()

        self.db.export_operations_csv()
        return dict(row), True

    def sync_message_approval(self, message_id: str, approval_status: str) -> int:
        """Update pending operations when a message is approved or rejected."""
        target_status = {
            "approved": "approved",
            "rejected": "cancelled",
            "superseded": "cancelled",
            "pending_review": "pending_approval",
        }.get(approval_status)
        if not target_status:
            return 0

        with self.db.connect() as conn:
            cur = conn.execute(
                """
                UPDATE operations
                SET status = ?
                WHERE message_id = ? AND status IN ('pending_approval', 'approved')
                """,
                (target_status, message_id),
            )
            count = cur.rowcount

        if count:
            self.db.export_operations_csv()
        return count

    def list_operations(self, status: str | None = None) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM operations WHERE status = ? ORDER BY operation_id",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM operations ORDER BY operation_id").fetchall()
            return [dict(r) for r in rows]

    def get_approved_operations(self) -> list[dict[str, Any]]:
        return self.list_operations(status="approved")

    def get_execution_history(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM operations
                WHERE executed_at != ''
                   OR status IN ('sent_ui', 'uncertain', 'skipped_duplicate', 'failed', 'stopped_security_prompt')
                ORDER BY executed_at DESC, operation_id DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def count_sends_today(self, today_prefix: str | None = None) -> int:
        prefix = today_prefix or datetime.now().astimezone().strftime("%Y-%m-%d")
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM operations
                WHERE status IN ('sent_ui', 'uncertain', 'executing')
                  AND executed_at LIKE ?
                """,
                (f"{prefix}%",),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def mark_result(
        self,
        operation_id: str,
        status: str,
        *,
        executed_at: str | None = None,
        error: str = "",
        screenshot: str = "",
    ) -> dict[str, Any]:
        ts = executed_at if executed_at is not None else utc_now_iso()
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            if not existing:
                raise KeyError(f"Unknown operation_id: {operation_id}")
            conn.execute(
                """
                UPDATE operations
                SET status = ?, executed_at = ?, last_error = ?, screenshot = ?
                WHERE operation_id = ?
                """,
                (status, ts, error, screenshot, operation_id),
            )
            row = conn.execute(
                "SELECT * FROM operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
        self.db.export_operations_csv()
        return dict(row)
