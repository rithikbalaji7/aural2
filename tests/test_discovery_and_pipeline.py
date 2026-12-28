"""Tests for discovery matching, anti-fabrication guard, and end-to-end pipeline."""

from pathlib import Path
from unittest.mock import MagicMock

from aural.ai.llm_client import LLMClient
from aural.discovery.profile_matcher import ProfileMatcher
from aural.discovery.profile_search import ProfileSearcher, SearchResult
from aural.pipeline import AuralPipeline
from config.settings import Settings


def test_matcher_never_fabricates_url_not_in_candidates(tmp_path: Path):
    settings = Settings.from_env(root_dir=tmp_path)
    fake_llm = MagicMock(spec=LLMClient)
    fake_llm.is_configured = True
    fake_llm.complete_json.return_value = {
        "selected_url": "https://www.linkedin.com/in/hallucinated-url",
        "confidence_score": 0.99,
        "is_ambiguous": False,
        "reasoning": "Hallucinated",
        "profile_summary": "",
    }

    candidates = [
        SearchResult(
            title="Ada Lovelace - Analytical Engines | LinkedIn",
            url="https://www.linkedin.com/in/ada-lovelace-real",
            snippet="Mathematician at Analytical Engines",
            source_provider="serper",
            rank=1,
        )
    ]
    matcher = ProfileMatcher(settings, llm_client=fake_llm)
    decision = matcher.match(
        name="Ada Lovelace",
        company="Analytical Engines",
        job_title="Mathematician",
        candidates=candidates,
    )
    # Must NOT return the hallucinated URL; falls back to real candidate
    assert decision.linkedin_url == "https://www.linkedin.com/in/ada-lovelace-real"


def test_end_to_end_pipeline_with_mocked_search_and_llm(tmp_path: Path):
    settings = Settings.from_env(root_dir=tmp_path)
    settings.input_names_csv.write_text(
        "name,company,job_title,additional_context\n"
        "Ada Lovelace,Analytical Engines,Mathematician,Met at conference\n"
        "Unknown Person,Mystery Corp,Engineer,\n",
        encoding="utf-8",
    )

    mock_searcher = MagicMock(spec=ProfileSearcher)
    mock_searcher.provider = "serper"

    def fake_search(name, company="", job_title="", additional_context=""):
        if "Ada" in name:
            return (
                'site:linkedin.com/in/ "Ada Lovelace" "Analytical Engines"',
                [
                    SearchResult(
                        title="Ada Lovelace - Mathematician at Analytical Engines | LinkedIn",
                        url="https://www.linkedin.com/in/ada-lovelace",
                        snippet="Mathematician working on Analytical Engines.",
                        source_provider="serper",
                        rank=1,
                    )
                ],
            )
        return ('site:linkedin.com/in/ "Unknown Person"', [])

    mock_searcher.search_person.side_effect = fake_search

    mock_llm = MagicMock(spec=LLMClient)
    mock_llm.is_configured = True
    mock_llm.complete_json.return_value = {
        "selected_url": "https://www.linkedin.com/in/ada-lovelace",
        "confidence_score": 0.94,
        "is_ambiguous": False,
        "reasoning": "Exact name, company, and title match.",
        "profile_summary": "Mathematician at Analytical Engines.",
    }
    mock_llm.complete.return_value = (
        "Hi Ada, great meeting you at the conference! Loved learning about your work at Analytical Engines."
    )

    pipeline = AuralPipeline(settings, searcher=mock_searcher, llm_client=mock_llm)
    summary = pipeline.run_automatic_pipeline()

    assert summary.import_summary.added == 2
    assert summary.discovered_count == 2
    assert summary.verified_count == 1
    assert summary.not_found_count == 1
    assert summary.messages_created == 1
    assert summary.operations_created == 1

    # Verify CSVs were generated
    assert settings.people_results_csv.exists()
    assert settings.messages_csv.exists()
    assert settings.operations_csv.exists()
    assert settings.discovery_history_csv.exists()

    # Approving message updates linked operation to approved
    msgs = pipeline.message_manager.list_messages()
    assert len(msgs) == 1
    pipeline.approve_message(msgs[0]["message_id"])
    ops = pipeline.operations_manager.list_operations(status="approved")
    assert len(ops) == 1
    assert ops[0]["linkedin_url"] == "https://www.linkedin.com/in/ada-lovelace"
