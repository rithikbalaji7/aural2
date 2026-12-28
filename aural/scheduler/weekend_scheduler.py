"""Persistent weekend automation scheduler with interruption recovery."""

from __future__ import annotations

import json
import logging
import signal
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from aural.db import Database, utc_now_iso
from aural.pipeline import AuralPipeline, PipelineSummary
from config.settings import Settings

logger = logging.getLogger("aural.scheduler.weekend_scheduler")


class WeekendScheduler:
    """Runs weekend prospect discovery, message generation, and reporting."""

    def __init__(
        self,
        settings: Settings,
        *,
        pipeline: AuralPipeline | None = None,
    ) -> None:
        self.settings = settings
        self.pipeline = pipeline or AuralPipeline(settings)
        self.db: Database = self.pipeline.db
        self._stop_requested = False

    def is_weekend(self, dt: datetime | None = None) -> bool:
        current = dt or datetime.now().astimezone()
        return current.weekday() in self.settings.weekend_days

    def get_interrupted_run(self) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM weekend_runs
                WHERE status IN ('running', 'interrupted')
                ORDER BY started_at DESC
                LIMIT 1
                """
            ).fetchone()
            return dict(row) if row else None

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM weekend_runs ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def run_once(
        self,
        *,
        force: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Execute (or resume) a weekend automation run."""
        current = now or datetime.now().astimezone()
        if not force and not self.is_weekend(current):
            return {
                "executed": False,
                "reason": (
                    f"Today ({current.strftime('%A')}) is not a configured weekend day "
                    f"({self.settings.weekend_days}). Use force=True to run anyway."
                ),
            }

        interrupted = self.get_interrupted_run()
        if interrupted:
            run_id = interrupted["run_id"]
            resumed = True
            logger.info("Resuming interrupted weekend run %s from checkpoint %s", run_id, interrupted["last_checkpoint"])
        else:
            run_id = f"WKND-{current.strftime('%Y%m%d-%H%M%S')}"
            resumed = False
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO weekend_runs (run_id, status, started_at, last_checkpoint)
                    VALUES (?, 'running', ?, 'started')
                    """,
                    (run_id, utc_now_iso()),
                )

        summary = PipelineSummary()
        try:
            self._update_checkpoint(run_id, "import_names")
            summary.import_summary = self.pipeline.import_names()

            self._update_checkpoint(run_id, "discover_profiles")
            pending = self.pipeline.people_manager.get_pending_discovery()
            for person in pending:
                updated = self.pipeline.discover_person(person["person_id"])
                summary.discovered_count += 1
                st = updated["verification_status"]
                if st == "verified":
                    summary.verified_count += 1
                elif st in {"needs_review", "ambiguous"}:
                    summary.needs_review_count += 1
                elif st == "not_found":
                    summary.not_found_count += 1

            self._update_checkpoint(run_id, "generate_messages_and_operations")
            msgs_created, ops_created = self.pipeline.generate_messages_and_operations()
            summary.messages_created = msgs_created
            summary.operations_created = ops_created

            self._update_checkpoint(run_id, "generate_report")
            report_payload = {
                "run_id": run_id,
                "resumed_from_interruption": resumed,
                "completed_at": utc_now_iso(),
                "import": {
                    "total_rows": summary.import_summary.total_rows,
                    "added": summary.import_summary.added,
                    "updated": summary.import_summary.updated,
                    "unchanged": summary.import_summary.unchanged,
                },
                "discovery": {
                    "processed": summary.discovered_count,
                    "verified": summary.verified_count,
                    "needs_review": summary.needs_review_count,
                    "not_found": summary.not_found_count,
                },
                "messages_created": summary.messages_created,
                "operations_created": summary.operations_created,
                "errors": summary.errors,
            }
            report_path = self._write_report(run_id, report_payload)

            with self.db.connect() as conn:
                conn.execute(
                    """
                    UPDATE weekend_runs
                    SET status = 'completed', completed_at = ?, last_checkpoint = 'completed',
                        summary_json = ?, report_path = ?
                    WHERE run_id = ?
                    """,
                    (
                        utc_now_iso(),
                        json.dumps(report_payload, indent=2),
                        str(report_path),
                        run_id,
                    ),
                )
            return {"executed": True, **report_payload, "report_path": str(report_path)}

        except Exception as exc:
            logger.exception("Weekend run %s interrupted: %s", run_id, exc)
            with self.db.connect() as conn:
                conn.execute(
                    """
                    UPDATE weekend_runs
                    SET status = 'interrupted', summary_json = ?
                    WHERE run_id = ?
                    """,
                    (json.dumps({"error": f"{type(exc).__name__}: {exc}"}), run_id),
                )
            raise

    def _update_checkpoint(self, run_id: str, checkpoint: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE weekend_runs SET status = 'running', last_checkpoint = ? WHERE run_id = ?",
                (checkpoint, run_id),
            )

    def _write_report(self, run_id: str, payload: dict[str, Any]) -> Path:
        self.settings.logs_dir.mkdir(parents=True, exist_ok=True)
        json_path = self.settings.logs_dir / f"weekend_report_{run_id}.json"
        md_path = self.settings.logs_dir / f"weekend_report_{run_id}.md"

        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        md_lines = [
            f"# Aural Weekend Execution Report ({run_id})",
            "",
            f"- Completed at: `{payload['completed_at']}`",
            f"- Resumed from interruption: `{payload['resumed_from_interruption']}`",
            "",
            "## Input & Import",
            f"- Total rows: {payload['import']['total_rows']}",
            f"- Added: {payload['import']['added']}",
            f"- Updated: {payload['import']['updated']}",
            f"- Unchanged: {payload['import']['unchanged']}",
            "",
            "## Discovery",
            f"- Processed: {payload['discovery']['processed']}",
            f"- Verified: {payload['discovery']['verified']}",
            f"- Needs review / ambiguous: {payload['discovery']['needs_review']}",
            f"- Not found: {payload['discovery']['not_found']}",
            "",
            "## Messages & Operations",
            f"- Messages created: {payload['messages_created']}",
            f"- Operations created: {payload['operations_created']}",
        ]
        md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return md_path

    def start_daemon(self) -> None:
        """Run a persistent scheduler loop that executes once per weekend day."""
        def _handle_stop(signum: int, _frame: Any) -> None:
            logger.info("Received signal %s; stopping weekend scheduler gracefully.", signum)
            self._stop_requested = True

        signal.signal(signal.SIGINT, _handle_stop)
        signal.signal(signal.SIGTERM, _handle_stop)

        last_run_date: str | None = None
        logger.info(
            "Weekend scheduler started (days=%s, hour>=%d, poll=%ds).",
            self.settings.weekend_days,
            self.settings.weekend_run_hour,
            self.settings.scheduler_poll_seconds,
        )

        while not self._stop_requested:
            now = datetime.now().astimezone()
            today_key = now.strftime("%Y-%m-%d")
            if (
                self.is_weekend(now)
                and now.hour >= self.settings.weekend_run_hour
                and last_run_date != today_key
            ):
                try:
                    self.run_once(force=False, now=now)
                    last_run_date = today_key
                except Exception as exc:
                    logger.error("Weekend daemon run failed: %s", exc)
            time.sleep(self.settings.scheduler_poll_seconds)
