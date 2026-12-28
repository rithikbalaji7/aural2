"""AI-powered personalized LinkedIn message generator."""

from __future__ import annotations

import logging
import re
from typing import Any

from aural.ai.llm_client import LLMClient, LLMRequestError
from config.settings import Settings

logger = logging.getLogger("aural.ai.message_generator")

MESSAGE_SYSTEM_PROMPT = """You are writing a personalized LinkedIn direct message on behalf of the user.
Requirements:
1. Sound natural, warm, respectful, and genuinely personalized — never generic or spammy.
2. Reference the recipient's role, company, or public background only if provided. Do not invent facts.
3. Keep it concise (2-3 sentences, under 350 characters).
4. Return ONLY the final message text with no quotes, no markdown, and no placeholder brackets like [Name].
"""


class MessageGenerator:
    """Generates personalized outreach messages using LLM or configurable templates."""

    def __init__(self, settings: Settings, llm_client: LLMClient | None = None) -> None:
        self.settings = settings
        self.llm_client = llm_client or LLMClient(settings)

    def generate(self, person: dict[str, Any]) -> str:
        name = (person.get("name") or "").strip()
        first_name = name.split()[0] if name else "there"
        company = (person.get("company") or "").strip()
        job_title = (person.get("job_title") or "").strip()
        context = (person.get("additional_context") or "").strip()
        profile_summary = (person.get("profile_summary") or "").strip()

        if self.llm_client.is_configured:
            try:
                user_prompt = (
                    f"Outreach Instructions:\n{self.settings.outreach_instructions}\n\n"
                    f"Sender Name: {self.settings.sender_name or '(not specified)'}\n\n"
                    f"Recipient:\n"
                    f"- Name: {name}\n"
                    f"- Company: {company or '(not provided)'}\n"
                    f"- Job Title: {job_title or '(not provided)'}\n"
                    f"- Additional Context: {context or '(not provided)'}\n"
                    f"- Public Profile Summary: {profile_summary or '(not provided)'}\n\n"
                    f"Reference Templates (for tone/style only):\n"
                    + "\n".join(f"- {t}" for t in self.settings.message_templates)
                )
                generated = self.llm_client.complete(
                    MESSAGE_SYSTEM_PROMPT,
                    user_prompt,
                    temperature=0.5,
                    json_mode=False,
                )
                cleaned = self._clean_message(generated)
                if cleaned and "[" not in cleaned and "]" not in cleaned:
                    return cleaned
            except LLMRequestError as exc:
                logger.warning(
                    "LLM message generation failed for %s, using template fallback: %s",
                    name,
                    exc,
                )

        return self._render_template_fallback(
            first_name=first_name,
            full_name=name,
            company=company,
            job_title=job_title,
            context=context,
        )

    @staticmethod
    def _clean_message(text: str) -> str:
        cleaned = text.strip().strip('"').strip("'")
        cleaned = re.sub(r"\s+", " ", cleaned)
        return cleaned

    def _render_template_fallback(
        self,
        *,
        first_name: str,
        full_name: str,
        company: str,
        job_title: str,
        context: str,
    ) -> str:
        if job_title and company:
            base = (
                f"Hi {first_name}, I came across your profile and noticed your work as "
                f"{job_title} at {company}. Would love to connect!"
            )
        elif company:
            base = (
                f"Hi {first_name}, I noticed your work at {company} and wanted to "
                f"connect here on LinkedIn."
            )
        elif job_title:
            base = (
                f"Hi {first_name}, I noticed your background as {job_title} and "
                f"wanted to connect here on LinkedIn."
            )
        else:
            base = f"Hi {first_name}, hope you're doing well! Wanted to connect here on LinkedIn."

        if context and len(base) + len(context) < 320:
            base = f"{base} ({context})"
        return base
