"""SQLite database management and CSV synchronization for Aural."""

from __future__ import annotations

import csv
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from config.settings import Settings


PEOPLE_CSV_FIELDS = [
    "person_id",
    "name",
    "company",
    "job_title",
    "linkedin_url",
    "confidence_score",
    "discovery_date",
    "verification_status",
]

MESSAGES_CSV_FIELDS = [
    "message_id",
    "person_id",
    "linkedin_url",
    "message_content",
    "generation_date",
    "approval_status",
]

OPERATIONS_CSV_FIELDS = [
    "operation_id",
    "person_id",
    "person_name",
    "linkedin_url",
    "message_id",
    "message_content",
    "status",
    "created_at",
    "executed_at",
]

DISCOVERY_HISTORY_CSV_FIELDS = [
    "history_id",
    "person_id",
    "name",
    "query",
    "search_provider",
    "candidate_count",
    "selected_url",
    "confidence_score",
    "verification_status",
    "reasoning",
    "timestamp",
]

INPUT_CSV_FIELDS = [
    "name",
    "company",
    "job_title",
    "additional_context",
]


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Database:
    """Thread-safe SQLite wrapper with automatic schema creation and CSV export."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_path = settings.db_path
        self.settings.ensure_directories()
        self._init_schema()
        self._ensure_input_csv_exists()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS people (
                    person_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL,
                    company TEXT NOT NULL DEFAULT '',
                    normalized_company TEXT NOT NULL DEFAULT '',
                    job_title TEXT NOT NULL DEFAULT '',
                    additional_context TEXT NOT NULL DEFAULT '',
                    linkedin_url TEXT NOT NULL DEFAULT '',
                    confidence_score REAL NOT NULL DEFAULT 0.0,
                    discovery_date TEXT NOT NULL DEFAULT '',
                    verification_status TEXT NOT NULL DEFAULT 'pending',
                    match_reasoning TEXT NOT NULL DEFAULT '',
                    profile_summary TEXT NOT NULL DEFAULT '',
                    input_hash TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_people_norm
                    ON people(normalized_name, normalized_company);

                CREATE INDEX IF NOT EXISTS idx_people_url
                    ON people(linkedin_url);

                CREATE TABLE IF NOT EXISTS messages (
                    message_id TEXT PRIMARY KEY,
                    person_id TEXT NOT NULL,
                    linkedin_url TEXT NOT NULL,
                    message_content TEXT NOT NULL,
                    generation_date TEXT NOT NULL,
                    approval_status TEXT NOT NULL DEFAULT 'pending_review',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (person_id) REFERENCES people(person_id)
                );

                CREATE INDEX IF NOT EXISTS idx_messages_person
                    ON messages(person_id);

                CREATE TABLE IF NOT EXISTS operations (
                    operation_id TEXT PRIMARY KEY,
                    person_id TEXT NOT NULL,
                    person_name TEXT NOT NULL,
                    linkedin_url TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    message_content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending_approval',
                    created_at TEXT NOT NULL,
                    executed_at TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    screenshot TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (person_id) REFERENCES people(person_id),
                    FOREIGN KEY (message_id) REFERENCES messages(message_id)
                );

                CREATE INDEX IF NOT EXISTS idx_operations_status
                    ON operations(status);

                CREATE INDEX IF NOT EXISTS idx_operations_person
                    ON operations(person_id);

                CREATE TABLE IF NOT EXISTS discovery_history (
                    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    query TEXT NOT NULL,
                    search_provider TEXT NOT NULL,
                    candidate_count INTEGER NOT NULL DEFAULT 0,
                    selected_url TEXT NOT NULL DEFAULT '',
                    confidence_score REAL NOT NULL DEFAULT 0.0,
                    verification_status TEXT NOT NULL,
                    reasoning TEXT NOT NULL DEFAULT '',
                    timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS weekend_runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT NOT NULL DEFAULT '',
                    last_checkpoint TEXT NOT NULL DEFAULT '',
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    report_path TEXT NOT NULL DEFAULT ''
                );
                """
            )

    def _ensure_input_csv_exists(self) -> None:
        if not self.settings.input_names_csv.exists():
            self._write_csv(self.settings.input_names_csv, INPUT_CSV_FIELDS, [])

    @staticmethod
    def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow({field: row.get(field, "") for field in fieldnames})

    def next_id(self, conn: sqlite3.Connection, table: str, id_col: str, prefix: str) -> str:
        rows = conn.execute(f"SELECT {id_col} FROM {table}").fetchall()
        max_num = 0
        for row in rows:
            val = str(row[id_col])
            if val.startswith(prefix):
                suffix = val[len(prefix):]
                if suffix.isdigit():
                    max_num = max(max_num, int(suffix))
        return f"{prefix}{max_num + 1:04d}"

    def export_all_csvs(self) -> None:
        self.export_people_csv()
        self.export_messages_csv()
        self.export_operations_csv()
        self.export_discovery_history_csv()

    def export_people_csv(self) -> Path:
        with self.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT person_id, name, company, job_title, linkedin_url, "
                    "confidence_score, discovery_date, verification_status "
                    "FROM people ORDER BY person_id"
                ).fetchall()
            ]
        self._write_csv(self.settings.people_results_csv, PEOPLE_CSV_FIELDS, rows)
        return self.settings.people_results_csv

    def export_messages_csv(self) -> Path:
        with self.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT message_id, person_id, linkedin_url, message_content, "
                    "generation_date, approval_status "
                    "FROM messages ORDER BY message_id"
                ).fetchall()
            ]
        self._write_csv(self.settings.messages_csv, MESSAGES_CSV_FIELDS, rows)
        return self.settings.messages_csv

    def export_operations_csv(self) -> Path:
        with self.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT operation_id, person_id, person_name, linkedin_url, "
                    "message_id, message_content, status, created_at, executed_at "
                    "FROM operations ORDER BY operation_id"
                ).fetchall()
            ]
        self._write_csv(self.settings.operations_csv, OPERATIONS_CSV_FIELDS, rows)
        return self.settings.operations_csv

    def export_discovery_history_csv(self) -> Path:
        with self.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT history_id, person_id, name, query, search_provider, "
                    "candidate_count, selected_url, confidence_score, "
                    "verification_status, reasoning, timestamp "
                    "FROM discovery_history ORDER BY history_id"
                ).fetchall()
            ]
        self._write_csv(
            self.settings.discovery_history_csv,
            DISCOVERY_HISTORY_CSV_FIELDS,
            rows,
        )
        return self.settings.discovery_history_csv
