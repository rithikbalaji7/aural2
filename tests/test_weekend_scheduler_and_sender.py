"""Tests for weekend scheduler recovery and LinkedIn message sender integration."""

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from aural.discovery.profile_search import ProfileSearcher, SearchResult
from aural.messaging.message_sender import MessageSender
from aural.pipeline import AuralPipeline
from aural.scheduler.weekend_scheduler import WeekendScheduler
from config.settings import Settings


def test_weekend_scheduler_day_check_and_recovery(tmp_path: Path):
    settings = Settings.from_env(root_dir=tmp_path)
    settings.input_names_csv.write_text(
        "name,company,job_title,additional_context\n"
        "Grace Hopper,US Navy,Rear Admiral,\n",
        encoding="utf-8",
    )

    mock_searcher = MagicMock(spec=ProfileSearcher)
    mock_searcher.provider = "serper"
    mock_searcher.search_person.return_value = (
        'site:linkedin.com/in/ "Grace Hopper"',
        [
            SearchResult(
                title="Grace Hopper - Rear Admiral - US Navy | LinkedIn",
                url="https://www.linkedin.com/in/grace-hopper",
                snippet="Rear Admiral at US Navy.",
                source_provider="serper",
                rank=1,
            )
        ],
    )

    pipeline = AuralPipeline(settings, searcher=mock_searcher)
    scheduler = WeekendScheduler(settings, pipeline=pipeline)

    # Monday (2026-12-28 is Monday) should not run unless forced
    monday = datetime(2026, 12, 28, 10, 0, 0)
    res_weekday = scheduler.run_once(force=False, now=monday)
    assert res_weekday["executed"] is False

    # Simulate an interrupted run in DB
    with pipeline.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO weekend_runs (run_id, status, started_at, last_checkpoint)
            VALUES ('WKND-TEST-INTERRUPTED', 'interrupted', '2026-12-27T09:00:00', 'import_names')
            """
        )

    # Sunday (2026-12-27) resumes interrupted run and completes
    sunday = datetime(2026, 12, 27, 10, 0, 0)
    res_weekend = scheduler.run_once(force=False, now=sunday)
    assert res_weekend["executed"] is True
    assert res_weekend["run_id"] == "WKND-TEST-INTERRUPTED"
    assert res_weekend["resumed_from_interruption"] is True
    assert Path(res_weekend["report_path"]).exists()


def test_message_sender_dry_run_and_security_stop(tmp_path: Path):
    settings = Settings.from_env(root_dir=tmp_path)
    pipeline = AuralPipeline(settings)
    person = pipeline.people_manager.add_person("Test User", "Acme", "Engineer")
    pipeline.people_manager.update_verification(
        person["person_id"],
        "verified",
        linkedin_url="https://www.linkedin.com/in/test-user",
    )
    msg, _ = pipeline.message_manager.create_message(
        person_id=person["person_id"],
        linkedin_url="https://www.linkedin.com/in/test-user",
        message_content="Hi Test User, nice to connect!",
        approval_status="pending_review",
    )
    pipeline.operations_manager.create_operation_for_message(msg["message_id"])

    sender = MessageSender(settings, db=pipeline.db)
    # Not approved yet -> 0 eligible
    assert sender.execute_approved_operations(dry_run=True).details == []

    # Approve message -> 1 eligible in dry run
    pipeline.approve_message(msg["message_id"])
    dry_res = sender.execute_approved_operations(dry_run=True)
    assert len(dry_res.details) == 1
    assert dry_res.details[0]["status"] == "dry_run_ready"

    # Simulate security prompt stop during live execution
    fake_page = MagicMock()
    fake_context = MagicMock()
    fake_context.pages = [fake_page]
    fake_page.url = "https://www.linkedin.com/feed/"
    fake_browser = MagicMock()
    fake_browser.contexts = [fake_context]
    fake_pw = MagicMock()
    fake_pw.chromium.connect_over_cdp.return_value = fake_browser
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_pw
    fake_cm.__exit__.return_value = False

    with patch("aural.messaging.message_sender.sync_playwright", return_value=fake_cm), \
         patch("aural.messaging.message_sender.legacy_sender.prior_attempts", return_value=set()), \
         patch("aural.messaging.message_sender.legacy_sender.send_to", return_value="stopped"):
        live_res = sender.execute_approved_operations(dry_run=False)

    assert live_res.attempted == 1
    assert live_res.stopped == 1
    ops = pipeline.operations_manager.list_operations()
    assert ops[0]["status"] == "stopped_security_prompt"


def test_message_sender_waits_20_to_40_seconds_and_enforces_daily_cap(tmp_path: Path):
    settings = Settings.from_env(root_dir=tmp_path)
    assert settings.linkedin_send_delay_min_seconds == 20
    assert settings.linkedin_send_delay_max_seconds == 40
    assert settings.linkedin_max_sends_per_day == 25

    settings.linkedin_max_sends_per_day = 2
    pipeline = AuralPipeline(settings)
    for idx, name in enumerate(("User One", "User Two", "User Three"), start=1):
        p = pipeline.people_manager.add_person(name, "Acme", "Engineer")
        pipeline.people_manager.update_verification(
            p["person_id"], "verified", linkedin_url=f"https://www.linkedin.com/in/user-{idx}"
        )
        m, _ = pipeline.message_manager.create_message(
            person_id=p["person_id"],
            linkedin_url=f"https://www.linkedin.com/in/user-{idx}",
            message_content=f"Hi {name}!",
            approval_status="pending_review",
        )
        pipeline.operations_manager.create_operation_for_message(m["message_id"])
        pipeline.approve_message(m["message_id"])

    fake_page = MagicMock()
    fake_page.url = "https://www.linkedin.com/feed/"
    fake_context = MagicMock()
    fake_context.pages = [fake_page]
    fake_browser = MagicMock()
    fake_browser.contexts = [fake_context]
    fake_pw = MagicMock()
    fake_pw.chromium.connect_over_cdp.return_value = fake_browser
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_pw
    fake_cm.__exit__.return_value = False

    sender = MessageSender(settings, db=pipeline.db)
    with patch("aural.messaging.message_sender.sync_playwright", return_value=fake_cm), \
         patch("aural.messaging.message_sender.legacy_sender.prior_attempts", return_value=set()), \
         patch("aural.messaging.message_sender.legacy_sender.send_to", return_value="sent_ui"):
        res = sender.execute_approved_operations(dry_run=False)

    assert res.sent_ui == 2
    assert res.deferred_daily_cap == 1
    fake_page.wait_for_timeout.assert_called_once()
    wait_ms = fake_page.wait_for_timeout.call_args[0][0]
    assert 20000 <= wait_ms <= 40000
