"""Tests for the fast approval window controller."""

from pathlib import Path

from aural.pipeline import AuralPipeline
from aural.ui.approval_window import ApprovalController
from config.settings import Settings


def test_approval_controller_approve_edit_and_bulk(tmp_path: Path):
    settings = Settings.from_env(root_dir=tmp_path)
    pipeline = AuralPipeline(settings)

    p1 = pipeline.people_manager.add_person("Ada Lovelace", "Analytical Engines", "Mathematician")
    pipeline.people_manager.update_verification(
        p1["person_id"], "verified", linkedin_url="https://www.linkedin.com/in/ada-lovelace"
    )
    p2 = pipeline.people_manager.add_person("Grace Hopper", "US Navy", "Rear Admiral")
    pipeline.people_manager.update_verification(
        p2["person_id"], "verified", linkedin_url="https://www.linkedin.com/in/grace-hopper"
    )
    pipeline.generate_messages_and_operations()

    controller = ApprovalController(pipeline)
    items = controller.get_pending_items()
    assert len(items) == 2

    # Approve first with edited text
    controller.approve_item(items[0]["message_id"], edited_text="Hi Ada, custom note!")
    msg1 = pipeline.message_manager.get_message(items[0]["message_id"])
    assert msg1["approval_status"] == "approved"
    assert msg1["message_content"] == "Hi Ada, custom note!"

    # Approve remaining via approve_all
    bulk_count = controller.approve_all()
    assert bulk_count == 1
    assert controller.result.approved_count == 2
    assert len(pipeline.operations_manager.get_approved_operations()) == 2
