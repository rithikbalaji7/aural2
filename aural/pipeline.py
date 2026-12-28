"""End-to-end orchestration pipeline: import -> discover -> generate -> create operations."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aural.ai.llm_client import LLMClient
from aural.ai.message_generator import MessageGenerator
from aural.contacts.people_manager import ImportSummary, PeopleManager
from aural.db import Database
from aural.discovery.profile_matcher import ProfileMatcher
from aural.discovery.profile_search import ProfileSearcher, SearchBlockedError, SearchProviderError
from aural.messaging.message_manager import MessageManager
from aural.operations.operations_manager import OperationsManager
from aural.operations.relationship_mapper import RelationshipMapper
from config.settings import Settings

logger = logging.getLogger("aural.pipeline")


@dataclass
class PipelineSummary:
    import_summary: ImportSummary = field(default_factory=ImportSummary)
    discovered_count: int = 0
    verified_count: int = 0
    needs_review_count: int = 0
    not_found_count: int = 0
    messages_created: int = 0
    operations_created: int = 0
    errors: list[str] = field(default_factory=list)


class AuralPipeline:
    """Coordinates discovery, message generation, and operations creation."""

    def __init__(
        self,
        settings: Settings,
        *,
        db: Database | None = None,
        searcher: ProfileSearcher | None = None,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.settings = settings
        self.db = db or Database(settings)
        self.llm_client = llm_client or LLMClient(settings)
        self.searcher = searcher or ProfileSearcher(settings)
        self.matcher = ProfileMatcher(settings, llm_client=self.llm_client)
        self.message_generator = MessageGenerator(settings, llm_client=self.llm_client)
        self.people_manager = PeopleManager(self.db)
        self.message_manager = MessageManager(self.db)
        self.operations_manager = OperationsManager(self.db)
        self.relationship_mapper = RelationshipMapper(self.db)

    def import_names(self, csv_path: Path | None = None) -> ImportSummary:
        return self.people_manager.import_from_csv(csv_path)

    def discover_person(self, person_id: str) -> dict[str, Any]:
        person = self.people_manager.get_person(person_id)
        if not person:
            raise KeyError(f"Unknown person_id: {person_id}")

        previous_url = person.get("linkedin_url", "")
        query, candidates = self.searcher.search_person(
            name=person["name"],
            company=person.get("company", ""),
            job_title=person.get("job_title", ""),
            additional_context=person.get("additional_context", ""),
        )
        decision = self.matcher.match(
            name=person["name"],
            company=person.get("company", ""),
            job_title=person.get("job_title", ""),
            additional_context=person.get("additional_context", ""),
            candidates=candidates,
        )
        updated = self.people_manager.record_discovery_decision(
            person_id,
            decision,
            query=query,
            search_provider=self.searcher.provider,
        )
        if decision.linkedin_url and previous_url and decision.linkedin_url != previous_url:
            self.relationship_mapper.sync_profile_url_change(person_id, decision.linkedin_url)
        return updated

    def discover_pending(self) -> list[dict[str, Any]]:
        pending = self.people_manager.get_pending_discovery()
        results: list[dict[str, Any]] = []
        for person in pending:
            results.append(self.discover_person(person["person_id"]))
        return results

    def generate_messages_and_operations(self) -> tuple[int, int]:
        """Generate messages and operations for all verified people without active messages."""
        verified_people = self.people_manager.list_people(verification_status="verified")
        messages_created = 0
        operations_created = 0

        for person in verified_people:
            if not person.get("linkedin_url"):
                continue
            text = self.message_generator.generate(person)
            msg, msg_created = self.message_manager.create_message(
                person_id=person["person_id"],
                linkedin_url=person["linkedin_url"],
                message_content=text,
                approval_status="pending_review",
            )
            if msg_created:
                messages_created += 1

            _, op_created = self.operations_manager.create_operation_for_message(
                msg["message_id"]
            )
            if op_created:
                operations_created += 1

        return messages_created, operations_created

    def run_automatic_pipeline(self, csv_path: Path | None = None) -> PipelineSummary:
        summary = PipelineSummary()
        summary.import_summary = self.import_names(csv_path)

        pending = self.people_manager.get_pending_discovery()
        for person in pending:
            try:
                updated = self.discover_person(person["person_id"])
                summary.discovered_count += 1
                status = updated["verification_status"]
                if status == "verified":
                    summary.verified_count += 1
                elif status in {"needs_review", "ambiguous"}:
                    summary.needs_review_count += 1
                elif status == "not_found":
                    summary.not_found_count += 1
            except (SearchBlockedError, SearchProviderError) as exc:
                msg = f"{person['person_id']} ({person['name']}): {exc}"
                logger.error("Discovery error: %s", msg)
                summary.errors.append(msg)
                if isinstance(exc, SearchBlockedError):
                    break
            except Exception as exc:
                msg = f"{person['person_id']} ({person['name']}): {type(exc).__name__}: {exc}"
                logger.exception("Unexpected discovery error for %s", person["person_id"])
                summary.errors.append(msg)

        msgs_created, ops_created = self.generate_messages_and_operations()
        summary.messages_created = msgs_created
        summary.operations_created = ops_created
        return summary

    def verify_person_and_prepare(
        self,
        person_id: str,
        *,
        linkedin_url: str | None = None,
        reasoning: str = "Manually verified by user.",
    ) -> dict[str, Any]:
        person = self.people_manager.get_person(person_id)
        if not person:
            raise KeyError(f"Unknown person_id: {person_id}")
        old_url = person.get("linkedin_url", "")
        updated = self.people_manager.update_verification(
            person_id,
            "verified",
            linkedin_url=linkedin_url,
            reasoning=reasoning,
        )
        new_url = updated.get("linkedin_url", "")
        if new_url and old_url and new_url != old_url:
            self.relationship_mapper.sync_profile_url_change(person_id, new_url)

        if new_url:
            text = self.message_generator.generate(updated)
            msg, _ = self.message_manager.create_message(
                person_id=person_id,
                linkedin_url=new_url,
                message_content=text,
                approval_status="pending_review",
            )
            self.operations_manager.create_operation_for_message(msg["message_id"])
        return updated

    def approve_message(self, message_id: str) -> dict[str, Any]:
        msg = self.message_manager.set_approval_status(message_id, "approved")
        self.operations_manager.create_operation_for_message(message_id)
        self.operations_manager.sync_message_approval(message_id, "approved")
        return msg

    def reject_message(self, message_id: str) -> dict[str, Any]:
        msg = self.message_manager.set_approval_status(message_id, "rejected")
        self.operations_manager.sync_message_approval(message_id, "rejected")
        return msg
