"""Maintains referential integrity across people, LinkedIn URLs, messages, and operations."""

from __future__ import annotations

import logging
from typing import Any

from aural.db import Database, utc_now_iso

logger = logging.getLogger("aural.operations.relationship_mapper")

MUTABLE_OPERATION_STATUSES = ("pending_approval", "approved")
HISTORICAL_OPERATION_STATUSES = (
    "sent_ui",
    "uncertain",
    "skipped_duplicate",
    "failed",
    "stopped_security_prompt",
    "cancelled",
)


class RelationshipMapper:
    """Propagates profile URL updates to future operations while preserving history."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def sync_profile_url_change(self, person_id: str, new_linkedin_url: str) -> dict[str, int]:
        """Update future messages and operations when a person's LinkedIn URL changes.

        Historical operations (already executed or failed) retain their original URL.
        """
        now = utc_now_iso()
        with self.db.connect() as conn:
            msg_cur = conn.execute(
                """
                UPDATE messages
                SET linkedin_url = ?, updated_at = ?
                WHERE person_id = ? AND approval_status IN ('pending_review', 'approved')
                """,
                (new_linkedin_url, now, person_id),
            )
            op_cur = conn.execute(
                """
                UPDATE operations
                SET linkedin_url = ?
                WHERE person_id = ? AND status IN ('pending_approval', 'approved')
                """,
                (new_linkedin_url, person_id),
            )
            updated_messages = msg_cur.rowcount
            updated_operations = op_cur.rowcount

        if updated_messages or updated_operations:
            logger.info(
                "Synced LinkedIn URL change for %s -> %s (messages=%d, future_operations=%d)",
                person_id,
                new_linkedin_url,
                updated_messages,
                updated_operations,
            )
            self.db.export_messages_csv()
            self.db.export_operations_csv()

        return {
            "updated_messages": updated_messages,
            "updated_operations": updated_operations,
        }

    def get_person_mapping(self, person_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            person = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (person_id,)
            ).fetchone()
            if not person:
                raise KeyError(f"Unknown person_id: {person_id}")
            messages = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM messages WHERE person_id = ? ORDER BY message_id",
                    (person_id,),
                ).fetchall()
            ]
            operations = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM operations WHERE person_id = ? ORDER BY operation_id",
                    (person_id,),
                ).fetchall()
            ]
        return {
            "person": dict(person),
            "messages": messages,
            "operations": operations,
        }
