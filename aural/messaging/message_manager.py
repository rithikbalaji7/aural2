"""Message lifecycle management and CSV export."""

from __future__ import annotations

import logging
from typing import Any

from aural.db import Database, utc_now_iso

logger = logging.getLogger("aural.messaging.message_manager")


class MessageManager:
    """Stores, deduplicates, and tracks approval status of generated messages."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create_message(
        self,
        *,
        person_id: str,
        linkedin_url: str,
        message_content: str,
        approval_status: str = "pending_review",
    ) -> tuple[dict[str, Any], bool]:
        """Create a message if no active duplicate exists for this person/URL.

        Returns (message_dict, created_new).
        """
        content = message_content.strip()
        if not content:
            raise ValueError("message_content cannot be empty.")
        if not linkedin_url:
            raise ValueError("linkedin_url is required to create a message.")

        now = utc_now_iso()
        with self.db.connect() as conn:
            existing = conn.execute(
                """
                SELECT * FROM messages
                WHERE person_id = ?
                  AND approval_status IN ('pending_review', 'approved')
                ORDER BY message_id DESC
                LIMIT 1
                """,
                (person_id,),
            ).fetchone()
            if existing:
                return dict(existing), False

            message_id = self.db.next_id(conn, "messages", "message_id", "MSG-")
            conn.execute(
                """
                INSERT INTO messages (
                    message_id, person_id, linkedin_url, message_content,
                    generation_date, approval_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    person_id,
                    linkedin_url,
                    content,
                    now,
                    approval_status,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()

        self.db.export_messages_csv()
        return dict(row), True

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_messages(self, approval_status: str | None = None) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            if approval_status:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE approval_status = ? ORDER BY message_id",
                    (approval_status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM messages ORDER BY message_id").fetchall()
            return [dict(r) for r in rows]

    def set_approval_status(self, message_id: str, approval_status: str) -> dict[str, Any]:
        if approval_status not in {"pending_review", "approved", "rejected", "superseded"}:
            raise ValueError(f"Invalid approval_status: {approval_status}")
        now = utc_now_iso()
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
            if not existing:
                raise KeyError(f"Unknown message_id: {message_id}")
            conn.execute(
                "UPDATE messages SET approval_status = ?, updated_at = ? WHERE message_id = ?",
                (approval_status, now, message_id),
            )
            row = conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
        self.db.export_messages_csv()
        return dict(row)

    def update_message_content(self, message_id: str, new_content: str) -> dict[str, Any]:
        cleaned = new_content.strip()
        if not cleaned:
            raise ValueError("Message content cannot be empty.")
        now = utc_now_iso()
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
            if not existing:
                raise KeyError(f"Unknown message_id: {message_id}")
            conn.execute(
                "UPDATE messages SET message_content = ?, updated_at = ? WHERE message_id = ?",
                (cleaned, now, message_id),
            )
            conn.execute(
                """
                UPDATE operations
                SET message_content = ?
                WHERE message_id = ? AND status IN ('pending_approval', 'approved')
                """,
                (cleaned, message_id),
            )
            row = conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
        self.db.export_messages_csv()
        self.db.export_operations_csv()
        return dict(row)
