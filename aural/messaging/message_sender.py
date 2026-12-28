"""LinkedIn messaging integration reusing the existing CDP Playwright workflow."""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from typing import Any

from playwright.sync_api import sync_playwright

import linkedin_send_messages as legacy_sender
from aural.db import Database, utc_now_iso
from aural.messaging.message_manager import MessageManager
from aural.operations.operations_manager import OperationsManager
from config.settings import Settings

logger = logging.getLogger("aural.messaging.message_sender")


@dataclass
class ExecutionSummary:
    attempted: int = 0
    sent_ui: int = 0
    skipped_duplicate: int = 0
    stopped: int = 0
    uncertain: int = 0
    failed: int = 0
    deferred_daily_cap: int = 0
    details: list[dict[str, str]] = field(default_factory=list)


class MessageSender:
    """Executes approved messaging operations via the existing LinkedIn CDP workflow."""

    def __init__(self, settings: Settings, db: Database | None = None) -> None:
        self.settings = settings
        self.db = db or Database(settings)
        self.operations_manager = OperationsManager(self.db)
        self.message_manager = MessageManager(self.db)

    def execute_approved_operations(self, *, dry_run: bool = False) -> ExecutionSummary:
        summary = ExecutionSummary()
        approved_ops = self.operations_manager.get_approved_operations()
        if not approved_ops:
            return summary

        prior_csv_attempts = legacy_sender.prior_attempts()
        completed_pairs = self._completed_operation_pairs()

        eligible: list[dict[str, Any]] = []
        for op in approved_ops:
            msg = self.message_manager.get_message(op["message_id"])
            if not msg or msg["approval_status"] != "approved":
                logger.info(
                    "Skipping %s: linked message %s is not approved.",
                    op["operation_id"],
                    op["message_id"],
                )
                continue

            pair = (op["linkedin_url"], op["message_content"])
            if pair in prior_csv_attempts or pair in completed_pairs:
                self.operations_manager.mark_result(
                    op["operation_id"],
                    "skipped_duplicate",
                    error="Duplicate send prevented by prior execution record.",
                )
                summary.skipped_duplicate += 1
                summary.details.append(
                    {
                        "operation_id": op["operation_id"],
                        "person_name": op["person_name"],
                        "status": "skipped_duplicate",
                    }
                )
                continue
            eligible.append(op)

        if self.settings.linkedin_max_sends_per_day > 0:
            sent_today = self.operations_manager.count_sends_today()
            remaining_quota = max(0, self.settings.linkedin_max_sends_per_day - sent_today)
            if len(eligible) > remaining_quota:
                summary.deferred_daily_cap = len(eligible) - remaining_quota
                logger.info(
                    "Daily send cap reached (%d/%d sent today); deferring %d operation(s).",
                    sent_today,
                    self.settings.linkedin_max_sends_per_day,
                    summary.deferred_daily_cap,
                )
                eligible = eligible[:remaining_quota]

        if not eligible or dry_run:
            for op in eligible:
                summary.details.append(
                    {
                        "operation_id": op["operation_id"],
                        "person_name": op["person_name"],
                        "status": "dry_run_ready",
                    }
                )
            return summary

        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(self.settings.cdp_url)
            contexts = browser.contexts
            if not contexts:
                raise RuntimeError("CDP connected, but no Chrome context is available.")
            pages = [p for p in contexts[0].pages if "linkedin.com" in p.url.lower()]
            if not pages:
                raise RuntimeError("No LinkedIn tab found in the attached Chrome session.")
            page = pages[0]
            page.set_default_timeout(10000)

            for idx, op in enumerate(eligible):
                op_id = op["operation_id"]
                name = op["person_name"]
                url = op["linkedin_url"]
                message = op["message_content"]

                summary.attempted += 1
                # Mark executing before clicking so interruptions cannot cause duplicate retries.
                self.operations_manager.mark_result(op_id, "executing", executed_at=utc_now_iso())

                try:
                    result = legacy_sender.send_to(page, name, url, message)
                except Exception as exc:
                    logger.exception("Error executing operation %s", op_id)
                    self.operations_manager.mark_result(
                        op_id,
                        "failed",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    summary.failed += 1
                    summary.details.append(
                        {"operation_id": op_id, "person_name": name, "status": "failed"}
                    )
                    break

                if result == "sent_ui":
                    self.operations_manager.mark_result(op_id, "sent_ui")
                    summary.sent_ui += 1
                elif result == "skipped":
                    self.operations_manager.mark_result(op_id, "skipped_duplicate")
                    summary.skipped_duplicate += 1
                elif result == "uncertain":
                    self.operations_manager.mark_result(
                        op_id,
                        "uncertain",
                        error="Send clicked once; UI confirmation was uncertain. No retry made.",
                    )
                    summary.uncertain += 1
                    summary.details.append(
                        {"operation_id": op_id, "person_name": name, "status": "uncertain"}
                    )
                    break
                else:
                    self.operations_manager.mark_result(
                        op_id,
                        "stopped_security_prompt",
                        error="Stopped due to LinkedIn security prompt or ambiguous UI control.",
                    )
                    summary.stopped += 1
                    summary.details.append(
                        {
                            "operation_id": op_id,
                            "person_name": name,
                            "status": "stopped_security_prompt",
                        }
                    )
                    break

                summary.details.append(
                    {"operation_id": op_id, "person_name": name, "status": result}
                )
                if idx + 1 < len(eligible) and self.settings.linkedin_send_delay_max_seconds > 0:
                    delay_s = random.uniform(
                        self.settings.linkedin_send_delay_min_seconds,
                        self.settings.linkedin_send_delay_max_seconds,
                    )
                    logger.info("Waiting %.1fs before next LinkedIn message.", delay_s)
                    page.wait_for_timeout(int(delay_s * 1000))

        return summary

    def _completed_operation_pairs(self) -> set[tuple[str, str]]:
        history = self.operations_manager.get_execution_history()
        return {
            (row["linkedin_url"], row["message_content"])
            for row in history
            if row["status"] in {"sent_ui", "uncertain", "skipped_duplicate"}
        }
