"""People database manager with deduplication and CSV import/export."""

from __future__ import annotations

import csv
import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aural.db import Database, utc_now_iso
from aural.discovery.profile_matcher import MatchDecision
from aural.discovery.url_validator import normalize_linkedin_url

logger = logging.getLogger("aural.contacts.people_manager")


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).lower()


def compute_input_hash(name: str, company: str, job_title: str, additional_context: str) -> str:
    raw = "|".join(
        [
            normalize_text(name),
            normalize_text(company),
            normalize_text(job_title),
            normalize_text(additional_context),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _pick_field(row: dict[str, str], *candidates: str) -> str:
    lowered = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
    for cand in candidates:
        if cand in lowered:
            return lowered[cand]
    return ""


@dataclass
class ImportSummary:
    total_rows: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped_invalid: int = 0
    new_person_ids: list[str] | None = None

    def __post_init__(self) -> None:
        if self.new_person_ids is None:
            self.new_person_ids = []


class PeopleManager:
    """Manages prospect records, deduplication, and discovery state."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def import_from_csv(self, csv_path: Path | None = None) -> ImportSummary:
        path = csv_path or self.db.settings.input_names_csv
        summary = ImportSummary()
        if not path.exists():
            logger.warning("Input CSV not found at %s", path)
            return summary

        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)

        now = utc_now_iso()
        with self.db.connect() as conn:
            for row in rows:
                summary.total_rows += 1
                name = _pick_field(row, "name", "full name", "full_name", "person_name")
                if not name:
                    summary.skipped_invalid += 1
                    continue
                company = _pick_field(row, "company", "organization", "org")
                job_title = _pick_field(row, "job_title", "job title", "title", "role")
                context = _pick_field(
                    row, "additional_context", "additional context", "context", "notes"
                )

                norm_name = normalize_text(name)
                norm_comp = normalize_text(company)
                in_hash = compute_input_hash(name, company, job_title, context)

                existing = conn.execute(
                    "SELECT * FROM people WHERE normalized_name = ? AND normalized_company = ?",
                    (norm_name, norm_comp),
                ).fetchone()

                # Also match if existing had empty company and only one person with that name exists
                if existing is None and norm_comp:
                    name_only = conn.execute(
                        "SELECT * FROM people WHERE normalized_name = ? AND normalized_company = ''",
                        (norm_name,),
                    ).fetchall()
                    if len(name_only) == 1:
                        existing = name_only[0]

                if existing is None:
                    person_id = self.db.next_id(conn, "people", "person_id", "PER-")
                    conn.execute(
                        """
                        INSERT INTO people (
                            person_id, name, normalized_name, company, normalized_company,
                            job_title, additional_context, linkedin_url, confidence_score,
                            discovery_date, verification_status, match_reasoning,
                            profile_summary, input_hash, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0.0, '', 'pending', '', '', ?, ?, ?)
                        """,
                        (
                            person_id,
                            name,
                            norm_name,
                            company,
                            norm_comp,
                            job_title,
                            context,
                            in_hash,
                            now,
                            now,
                        ),
                    )
                    summary.added += 1
                    summary.new_person_ids.append(person_id)
                elif existing["input_hash"] != in_hash:
                    new_status = (
                        "pending"
                        if existing["verification_status"] in {"not_found", "needs_review", "ambiguous", "pending"}
                        else existing["verification_status"]
                    )
                    conn.execute(
                        """
                        UPDATE people
                        SET name = ?, normalized_name = ?, company = ?, normalized_company = ?,
                            job_title = ?, additional_context = ?, input_hash = ?,
                            verification_status = ?, updated_at = ?
                        WHERE person_id = ?
                        """,
                        (
                            name,
                            norm_name,
                            company,
                            norm_comp,
                            job_title,
                            context,
                            in_hash,
                            new_status,
                            now,
                            existing["person_id"],
                        ),
                    )
                    summary.updated += 1
                else:
                    summary.unchanged += 1

        self.db.export_people_csv()
        return summary

    def add_person(
        self,
        name: str,
        company: str = "",
        job_title: str = "",
        additional_context: str = "",
    ) -> dict[str, Any]:
        norm_name = normalize_text(name)
        norm_comp = normalize_text(company)
        in_hash = compute_input_hash(name, company, job_title, additional_context)
        now = utc_now_iso()

        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM people WHERE normalized_name = ? AND normalized_company = ?",
                (norm_name, norm_comp),
            ).fetchone()
            if existing:
                return dict(existing)

            person_id = self.db.next_id(conn, "people", "person_id", "PER-")
            conn.execute(
                """
                INSERT INTO people (
                    person_id, name, normalized_name, company, normalized_company,
                    job_title, additional_context, linkedin_url, confidence_score,
                    discovery_date, verification_status, match_reasoning,
                    profile_summary, input_hash, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0.0, '', 'pending', '', '', ?, ?, ?)
                """,
                (
                    person_id,
                    name.strip(),
                    norm_name,
                    company.strip(),
                    norm_comp,
                    job_title.strip(),
                    additional_context.strip(),
                    in_hash,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (person_id,)
            ).fetchone()
        self.db.export_people_csv()
        return dict(row)

    def get_person(self, person_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (person_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_people(self, verification_status: str | None = None) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            if verification_status:
                rows = conn.execute(
                    "SELECT * FROM people WHERE verification_status = ? ORDER BY person_id",
                    (verification_status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM people ORDER BY person_id").fetchall()
            return [dict(r) for r in rows]

    def get_pending_discovery(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM people WHERE verification_status = 'pending' ORDER BY person_id"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_uncertain_matches(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM people
                WHERE verification_status IN ('needs_review', 'ambiguous', 'not_found')
                ORDER BY person_id
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def record_discovery_decision(
        self,
        person_id: str,
        decision: MatchDecision,
        *,
        query: str,
        search_provider: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (person_id,)
            ).fetchone()
            if not existing:
                raise KeyError(f"Unknown person_id: {person_id}")

            # Prevent duplicate assignment of the same LinkedIn URL to different people
            if decision.linkedin_url:
                dup = conn.execute(
                    "SELECT person_id FROM people WHERE linkedin_url = ? AND person_id != ?",
                    (decision.linkedin_url, person_id),
                ).fetchone()
                if dup:
                    logger.warning(
                        "LinkedIn URL %s already assigned to %s; flagging %s as ambiguous.",
                        decision.linkedin_url,
                        dup["person_id"],
                        person_id,
                    )
                    decision = MatchDecision(
                        linkedin_url=decision.linkedin_url,
                        confidence_score=min(decision.confidence_score, 0.5),
                        verification_status="ambiguous",
                        reasoning=(
                            f"{decision.reasoning} (Duplicate URL already linked to {dup['person_id']}.)"
                        ),
                        profile_summary=decision.profile_summary,
                        candidate_count=decision.candidate_count,
                    )

            conn.execute(
                """
                UPDATE people
                SET linkedin_url = ?, confidence_score = ?, discovery_date = ?,
                    verification_status = ?, match_reasoning = ?, profile_summary = ?,
                    updated_at = ?
                WHERE person_id = ?
                """,
                (
                    decision.linkedin_url,
                    decision.confidence_score,
                    now,
                    decision.verification_status,
                    decision.reasoning,
                    decision.profile_summary,
                    now,
                    person_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO discovery_history (
                    person_id, name, query, search_provider, candidate_count,
                    selected_url, confidence_score, verification_status, reasoning, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    person_id,
                    existing["name"],
                    query,
                    search_provider,
                    decision.candidate_count,
                    decision.linkedin_url,
                    decision.confidence_score,
                    decision.verification_status,
                    decision.reasoning,
                    now,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (person_id,)
            ).fetchone()

        self.db.export_people_csv()
        self.db.export_discovery_history_csv()
        return dict(updated)

    def update_verification(
        self,
        person_id: str,
        verification_status: str,
        *,
        linkedin_url: str | None = None,
        reasoning: str | None = None,
    ) -> dict[str, Any]:
        """Manually verify, reject, or correct a person's LinkedIn URL."""
        now = utc_now_iso()
        normalized_url: str | None = None
        if linkedin_url is not None:
            if linkedin_url.strip() == "":
                normalized_url = ""
            else:
                normalized_url = normalize_linkedin_url(linkedin_url)
                if not normalized_url:
                    raise ValueError(f"Invalid LinkedIn /in/ profile URL: {linkedin_url}")

        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (person_id,)
            ).fetchone()
            if not existing:
                raise KeyError(f"Unknown person_id: {person_id}")

            final_url = normalized_url if normalized_url is not None else existing["linkedin_url"]
            final_reasoning = reasoning if reasoning is not None else existing["match_reasoning"]
            conn.execute(
                """
                UPDATE people
                SET linkedin_url = ?, verification_status = ?, match_reasoning = ?, updated_at = ?
                WHERE person_id = ?
                """,
                (final_url, verification_status, final_reasoning, now, person_id),
            )
            updated = conn.execute(
                "SELECT * FROM people WHERE person_id = ?", (person_id,)
            ).fetchone()

        self.db.export_people_csv()
        return dict(updated)
