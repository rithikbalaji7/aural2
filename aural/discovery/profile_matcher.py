"""AI-assisted and deterministic profile matching for LinkedIn candidates."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from aural.ai.llm_client import LLMClient, LLMRequestError
from aural.discovery.profile_search import SearchResult
from aural.discovery.url_validator import validate_linkedin_url
from config.settings import Settings

logger = logging.getLogger("aural.discovery.profile_matcher")

SYSTEM_PROMPT = """You are a precise identity-matching assistant for LinkedIn prospect discovery.
Given a target person's details and a list of publicly indexed LinkedIn search results,
identify the single most likely LinkedIn profile URL ONLY if the evidence supports it.

Rules:
1. NEVER fabricate or modify a URL. You may only return a URL verbatim from the provided candidates, or "" if none match.
2. If multiple candidates could be the same person or the match is uncertain, set "is_ambiguous": true and lower "confidence_score".
3. Respond strictly with a JSON object with keys:
   - "selected_url": string (exact URL from candidates or "")
   - "confidence_score": float between 0.0 and 1.0
   - "is_ambiguous": boolean
   - "reasoning": short explanation string
   - "profile_summary": concise 1-sentence summary of the person's public role/company from the snippet
"""


@dataclass(frozen=True)
class MatchDecision:
    linkedin_url: str
    confidence_score: float
    verification_status: str  # verified | needs_review | ambiguous | not_found
    reasoning: str
    profile_summary: str
    candidate_count: int


def _tokenize(text: str) -> list[str]:
    return [tok for tok in re.findall(r"[a-z0-9]+", text.lower()) if len(tok) > 1]


def score_candidate_heuristically(
    result: SearchResult,
    *,
    name: str,
    company: str = "",
    job_title: str = "",
    additional_context: str = "",
) -> float:
    """Compute a transparent 0.0-1.0 heuristic match score."""
    title_low = result.title.lower()
    snippet_low = result.snippet.lower()
    combined = f"{title_low} {snippet_low}"
    slug = result.url.rstrip("/").split("/")[-1].lower().replace("-", " ")

    name_tokens = _tokenize(name)
    if not name_tokens:
        return 0.0

    # Name match in title/slug (up to 0.50)
    title_name_hits = sum(1 for t in name_tokens if t in title_low)
    slug_name_hits = sum(1 for t in name_tokens if t in slug)
    name_ratio = max(title_name_hits / len(name_tokens), slug_name_hits / len(name_tokens))
    score = 0.50 * name_ratio
    if name.strip().lower() in title_low:
        score += 0.08

    # Company match (up to 0.25)
    if company.strip():
        comp_tokens = _tokenize(company)
        if company.strip().lower() in combined:
            score += 0.25
        elif comp_tokens:
            hits = sum(1 for t in comp_tokens if t in combined)
            score += 0.20 * (hits / len(comp_tokens))

    # Job title match (up to 0.17)
    if job_title.strip():
        jt_tokens = _tokenize(job_title)
        if jt_tokens:
            hits = sum(1 for t in jt_tokens if t in combined)
            score += 0.17 * (hits / len(jt_tokens))

    # Additional context match (up to 0.08)
    if additional_context.strip():
        ctx_tokens = _tokenize(additional_context)
        if ctx_tokens:
            hits = sum(1 for t in ctx_tokens if t in combined)
            score += 0.08 * min(1.0, hits / max(1, min(len(ctx_tokens), 4)))

    # If no corroborating info was given, cap heuristic confidence so human/LLM reviews it
    if not company.strip() and not job_title.strip() and not additional_context.strip():
        score = min(score, 0.70)

    return round(min(max(score, 0.0), 1.0), 3)


class ProfileMatcher:
    """Evaluates search results with LLM + heuristic checks and validates selected URLs."""

    def __init__(self, settings: Settings, llm_client: LLMClient | None = None) -> None:
        self.settings = settings
        self.llm_client = llm_client or LLMClient(settings)

    def match(
        self,
        *,
        name: str,
        company: str = "",
        job_title: str = "",
        additional_context: str = "",
        candidates: list[SearchResult],
    ) -> MatchDecision:
        if not candidates:
            return MatchDecision(
                linkedin_url="",
                confidence_score=0.0,
                verification_status="not_found",
                reasoning="No valid LinkedIn /in/ profile URLs were returned by web search.",
                profile_summary="",
                candidate_count=0,
            )

        candidate_by_url = {c.url: c for c in candidates}
        heuristic_ranked = sorted(
            (
                (
                    score_candidate_heuristically(
                        c,
                        name=name,
                        company=company,
                        job_title=job_title,
                        additional_context=additional_context,
                    ),
                    c,
                )
                for c in candidates
            ),
            key=lambda pair: pair[0],
            reverse=True,
        )

        selected_url = ""
        confidence = 0.0
        is_ambiguous = False
        reasoning = ""
        profile_summary = ""

        if self.llm_client.is_configured:
            try:
                llm_out = self._evaluate_with_llm(
                    name=name,
                    company=company,
                    job_title=job_title,
                    additional_context=additional_context,
                    candidates=candidates,
                )
                raw_url = str(llm_out.get("selected_url", "")).strip()
                if raw_url:
                    # Strictly enforce that LLM selected an actual candidate URL (never fabricated)
                    validation = validate_linkedin_url(
                        raw_url,
                        check_reachability=self.settings.check_url_reachability,
                        timeout=self.settings.search_timeout_seconds,
                    )
                    if validation.is_valid and validation.normalized_url in candidate_by_url:
                        selected_url = validation.normalized_url
                        confidence = float(llm_out.get("confidence_score", 0.0))
                        is_ambiguous = bool(llm_out.get("is_ambiguous", False))
                        reasoning = str(llm_out.get("reasoning", "")).strip()
                        profile_summary = str(llm_out.get("profile_summary", "")).strip()
                    else:
                        logger.warning(
                            "LLM returned URL not in candidate list (%r); ignoring to prevent fabrication.",
                            raw_url,
                        )
                else:
                    reasoning = str(llm_out.get("reasoning", "LLM found no confident match.")).strip()
            except LLMRequestError as exc:
                logger.warning("LLM evaluation failed, falling back to heuristic scoring: %s", exc)

        # Fallback or non-LLM path
        if not selected_url and not reasoning:
            top_score, top_cand = heuristic_ranked[0]
            second_score = heuristic_ranked[1][0] if len(heuristic_ranked) > 1 else 0.0
            if top_score < 0.25:
                return MatchDecision(
                    linkedin_url="",
                    confidence_score=top_score,
                    verification_status="not_found",
                    reasoning="Top candidate scored below minimum name-match threshold.",
                    profile_summary="",
                    candidate_count=len(candidates),
                )
            selected_url = top_cand.url
            confidence = top_score
            is_ambiguous = len(heuristic_ranked) > 1 and (top_score - second_score) < 0.15 and second_score >= 0.40
            profile_summary = f"{top_cand.title} — {top_cand.snippet}".strip(" —")
            reasoning = (
                f"Heuristic match (score={top_score:.2f}"
                + (f", runner_up={second_score:.2f}" if len(heuristic_ranked) > 1 else "")
                + ")."
            )

        if not selected_url:
            return MatchDecision(
                linkedin_url="",
                confidence_score=0.0,
                verification_status="not_found",
                reasoning=reasoning or "No matching profile found.",
                profile_summary="",
                candidate_count=len(candidates),
            )

        validation = validate_linkedin_url(
            selected_url,
            check_reachability=self.settings.check_url_reachability,
            timeout=self.settings.search_timeout_seconds,
        )
        if not validation.is_valid:
            return MatchDecision(
                linkedin_url="",
                confidence_score=0.0,
                verification_status="not_found",
                reasoning=f"Selected URL failed validation: {validation.reason}",
                profile_summary="",
                candidate_count=len(candidates),
            )

        confidence = round(min(max(confidence, 0.0), 1.0), 3)
        if is_ambiguous:
            status = "ambiguous"
        elif confidence >= self.settings.confidence_auto_verify_threshold:
            status = "verified"
        elif confidence >= self.settings.confidence_review_threshold:
            status = "needs_review"
        else:
            status = "ambiguous"

        return MatchDecision(
            linkedin_url=validation.normalized_url,
            confidence_score=confidence,
            verification_status=status,
            reasoning=reasoning,
            profile_summary=profile_summary or candidate_by_url[validation.normalized_url].snippet,
            candidate_count=len(candidates),
        )

    def _evaluate_with_llm(
        self,
        *,
        name: str,
        company: str,
        job_title: str,
        additional_context: str,
        candidates: list[SearchResult],
    ) -> dict[str, object]:
        formatted_candidates = "\n\n".join(
            f"Candidate {c.rank}:\nTitle: {c.title}\nURL: {c.url}\nSnippet: {c.snippet}"
            for c in candidates
        )
        user_prompt = (
            f"Target Person:\n"
            f"- Name: {name}\n"
            f"- Company: {company or '(not provided)'}\n"
            f"- Job Title: {job_title or '(not provided)'}\n"
            f"- Additional Context: {additional_context or '(not provided)'}\n\n"
            f"Search Candidates:\n{formatted_candidates}"
        )
        return self.llm_client.complete_json(SYSTEM_PROMPT, user_prompt, temperature=0.1)
