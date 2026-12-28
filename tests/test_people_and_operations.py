"""Tests for people import, deduplication, operations, and URL-change mapping."""

from pathlib import Path

from aural.contacts.people_manager import PeopleManager
from aural.db import Database
from aural.messaging.message_manager import MessageManager
from aural.operations.operations_manager import OperationsManager
from aural.operations.relationship_mapper import RelationshipMapper
from config.settings import Settings


def _make_settings(tmp_path: Path) -> Settings:
    return Settings.from_env(root_dir=tmp_path)


def test_csv_import_deduplication_and_update(tmp_path: Path):
    settings = _make_settings(tmp_path)
    db = Database(settings)
    pm = PeopleManager(db)

    settings.input_names_csv.write_text(
        "Name,Company,Job title,Additional context\n"
        "Ada Lovelace,Analytical Engines,Mathematician,Conference\n"
        "Ada Lovelace,Analytical Engines,Mathematician,Conference\n"
        "Grace Hopper,US Navy,Rear Admiral,\n",
        encoding="utf-8",
    )
    summary1 = pm.import_from_csv()
    assert summary1.added == 2
    assert summary1.unchanged == 1

    # Re-importing same file adds 0 (all 3 rows in CSV are unchanged)
    summary2 = pm.import_from_csv()
    assert summary2.added == 0
    assert summary2.unchanged == 3

    # Updating context triggers update without creating duplicate
    settings.input_names_csv.write_text(
        "Name,Company,Job title,Additional context\n"
        "Ada Lovelace,Analytical Engines,Lead Mathematician,Updated context\n"
        "Grace Hopper,US Navy,Rear Admiral,\n",
        encoding="utf-8",
    )
    summary3 = pm.import_from_csv()
    assert summary3.updated == 1
    assert len(pm.list_people()) == 2
    assert settings.people_results_csv.exists()


def test_url_change_updates_future_operations_and_preserves_history(tmp_path: Path):
    settings = _make_settings(tmp_path)
    db = Database(settings)
    pm = PeopleManager(db)
    mm = MessageManager(db)
    om = OperationsManager(db)
    rm = RelationshipMapper(db)

    person = pm.add_person("Alan Turing", "Bletchley Park", "Cryptanalyst")
    pid = person["person_id"]
    old_url = "https://www.linkedin.com/in/alan-turing-old"
    new_url = "https://www.linkedin.com/in/alan-turing-new"

    # Historical sent operation
    msg1, _ = mm.create_message(
        person_id=pid,
        linkedin_url=old_url,
        message_content="First message",
        approval_status="approved",
    )
    op1, _ = om.create_operation_for_message(msg1["message_id"])
    om.mark_result(op1["operation_id"], "sent_ui", executed_at="2026-12-20T10:00:00+00:00")
    mm.set_approval_status(msg1["message_id"], "superseded")

    # Future pending operation
    msg2, _ = mm.create_message(
        person_id=pid,
        linkedin_url=old_url,
        message_content="Follow up message",
        approval_status="pending_review",
    )
    op2, created = om.create_operation_for_message(msg2["message_id"])
    assert created is True

    # Duplicate operation prevented
    _, created_dup = om.create_operation_for_message(msg2["message_id"])
    assert created_dup is False

    # Sync URL change
    sync_res = rm.sync_profile_url_change(pid, new_url)
    assert sync_res["updated_messages"] == 1
    assert sync_res["updated_operations"] == 1

    mapping = rm.get_person_mapping(pid)
    ops_by_id = {o["operation_id"]: o for o in mapping["operations"]}
    assert ops_by_id[op1["operation_id"]]["linkedin_url"] == old_url  # historical preserved
    assert ops_by_id[op2["operation_id"]]["linkedin_url"] == new_url  # future updated
