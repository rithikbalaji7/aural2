from fastapi.testclient import TestClient

from aural.ui.dashboard import create_app
from config.settings import Settings

H = {"X-Aural": "1"}
URL = "https://www.linkedin.com/in/asha-rao"


def make(tmp_path):
    s = Settings.from_env(root_dir=tmp_path)
    s.llm_provider, s.search_provider, s.cdp_url = "template", "mock", "http://127.0.0.1:1"
    s.openai_api_key = s.gemini_api_key = s.anthropic_api_key = ""
    return TestClient(create_app(s))


def test_routes(tmp_path):
    c = make(tmp_path)
    assert c.get("/").status_code == 200
    assert c.post("/api/people", json={"name": "X"}).status_code == 403
    assert c.post("/api/people", json={"name": ""}, headers=H).status_code == 400
    pid = c.post("/api/people", json={"name": "Asha Rao"}, headers=H).json()["person_id"]
    assert c.post(f"/api/people/{pid}/verify", json={"linkedin_url": "bad"}, headers=H).status_code == 400
    assert c.post(f"/api/people/{pid}/verify", json={"linkedin_url": URL}, headers=H).status_code == 200
    mid = c.get("/api/state").json()["pending"][0]["message_id"]
    assert c.post(f"/api/messages/{mid}/save", json={"content": "Hi Asha"}, headers=H).status_code == 200
    assert c.post(f"/api/messages/{mid}/approve", json={}, headers=H).status_code == 200
    assert c.post(f"/api/messages/{mid}/reject", json={}, headers=H).status_code == 409
    dry = c.post("/api/send", json={"dry_run": True}, headers=H).json()
    assert dry["details"][0]["status"] == "dry_run_ready"
    assert c.post("/api/send", json={"dry_run": False}, headers=H).status_code == 503
    assert c.post(f"/api/people/{pid}/reject", headers=H).status_code == 200
    assert c.post("/api/pipeline", headers=H).status_code == 200
    assert c.post("/api/weekend", headers=H).status_code == 200
    assert c.get("/api/state").json()["reports"]


def test_imports(tmp_path):
    c = make(tmp_path)
    text = f'Notes:\n"about emails"\n\nFirst Name,Last Name,URL,Connected On\nAsha,Rao,{URL},1 Jan 2026\n'
    assert c.post("/api/import", json={"csv": text}, headers=H).json()["added"] == 1
    assert c.post("/api/import", json={"csv": text}, headers=H).json()["added"] == 0
    assert c.post("/api/import", json={"csv": "name,company\nRavi,Acme\n"}, headers=H).json()["added"] == 1
    assert c.post("/api/import", json={"csv": "foo\n1"}, headers=H).status_code == 400


def test_open_chrome(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr("aural.ui.dashboard.shutil.which", lambda name: "chrome")
    monkeypatch.setattr("aural.ui.dashboard.subprocess.Popen", calls.append)
    assert make(tmp_path).post("/api/chrome", headers=H).json() == {"started": True}
    assert "--remote-debugging-port=1" in calls[0]


def test_add_with_url(tmp_path):
    c = make(tmp_path)
    r = c.post("/api/people", json={"name": "Asha Rao", "linkedin_url": URL}, headers=H)
    assert r.json()["verification_status"] == "verified"
    assert c.get("/api/state").json()["pending"][0]["linkedin_url"] == URL
    assert c.post("/api/people", json={"name": "B", "linkedin_url": "bad"}, headers=H).status_code == 400


def test_delete(tmp_path):
    c = make(tmp_path)
    pid = c.post("/api/people", json={"name": "Asha Rao", "linkedin_url": URL}, headers=H).json()["person_id"]
    assert c.post(f"/api/people/{pid}/delete", headers=H).status_code == 200
    state = c.get("/api/state").json()
    assert not state["contacts"] and not state["pending"] and not state["operations"]
    assert c.post(f"/api/people/{pid}/delete", headers=H).status_code == 404


def test_own_csv_with_url(tmp_path):
    c = make(tmp_path)
    text = f"name,company,linkedin_url\nAsha Rao,Acme,{URL}\nRavi,Acme,bad\n"
    r = c.post("/api/import", json={"csv": text}, headers=H).json()
    assert len(r["skipped"]) == 1
    asha = c.get("/api/state").json()["contacts"][0]
    assert (asha["linkedin_url"], asha["verification_status"]) == (URL, "verified")


def test_import_unified_format(tmp_path):
    c = make(tmp_path)
    text = f"name,company,job_title,linkedin_url,additional_context\nAsha Rao,Acme,Manager,{URL},Met\n"
    assert c.post("/api/import", json={"csv": text}, headers=H).json() == {"added": 1, "skipped": []}
    assert c.get("/api/state").json()["contacts"][0]["linkedin_url"] == URL


def test_retry_only_when_nothing_was_sent(tmp_path):
    from aural.operations.operations_manager import OperationsManager
    from aural.pipeline import AuralPipeline

    c = make(tmp_path)
    c.post("/api/people", json={"name": "Asha Rao", "linkedin_url": URL}, headers=H)
    s = Settings.from_env(root_dir=tmp_path)
    ops = OperationsManager(AuralPipeline(s).db)
    oid = ops.list_operations()[0]["operation_id"]
    ops.mark_result(oid, "failed", error="Something else")
    assert c.post(f"/api/operations/{oid}/retry", headers=H).status_code == 409
    ops.mark_result(oid, "failed", error="TimeoutError: Locator.wait_for: div[contenteditable]")
    assert c.post(f"/api/operations/{oid}/retry", headers=H).json()["status"] == "approved"


def test_retry_after_name_mismatch(tmp_path, monkeypatch):
    from aural.operations.operations_manager import OperationsManager
    from aural.pipeline import AuralPipeline
    import linkedin_send_messages as log

    monkeypatch.setattr(log, "RESULTS", tmp_path / "results.csv")
    c = make(tmp_path)
    c.post("/api/people", json={"name": "Asha Rao", "linkedin_url": URL}, headers=H)
    ops = OperationsManager(AuralPipeline(Settings.from_env(root_dir=tmp_path)).db)
    op = ops.list_operations()[0]
    ops.mark_result(op["operation_id"], "stopped_security_prompt")
    log.record(target_name="Asha Rao", message_text=op["message_content"], status="stopped_name_mismatch")
    r = c.post(f"/api/operations/{op['operation_id']}/retry", json={"name": "Asha R"}, headers=H)
    assert r.json()["status"] == "approved" and r.json()["person_name"] == "Asha R"


def test_group_drafts(tmp_path):
    c = make(tmp_path)
    csv_text = f"First Name,Last Name,URL\nAsha,Rao,{URL}\n"
    c.post("/api/import", json={"csv": csv_text}, headers=H)
    pid = c.get("/api/state").json()["contacts"][0]["person_id"]
    for text in ("Hi {name}", "Hello {name}"):
        assert c.post("/api/drafts", json={"template": text, "person_ids": [pid]}, headers=H).json()["added"] == 1
    state = c.get("/api/state").json()
    assert [m["message_content"] for m in state["pending"]] == ["Hello Asha"]
    assert state["operations"][0]["message_content"] == "Hello Asha"


def test_follow_up(tmp_path):
    from aural.operations.operations_manager import OperationsManager
    from aural.pipeline import AuralPipeline

    c = make(tmp_path)
    pid = c.post("/api/people", json={"name": "Asha Rao", "linkedin_url": URL}, headers=H).json()["person_id"]
    mid = c.get("/api/state").json()["pending"][0]["message_id"]
    c.post(f"/api/messages/{mid}/approve", json={}, headers=H)
    ops = OperationsManager(AuralPipeline(Settings.from_env(root_dir=tmp_path)).db)
    ops.mark_result(ops.list_operations()[0]["operation_id"], "sent_ui")
    body = {"template": "Following up, {name}", "person_ids": [pid]}
    assert c.post("/api/drafts", json=body, headers=H).json()["added"] == 0
    assert c.post("/api/drafts", json={**body, "again": True}, headers=H).json()["added"] == 1
    assert c.get("/api/state").json()["pending"][0]["message_content"] == "Following up, Asha"


def test_delete_contact_with_history(tmp_path):
    from aural.operations.operations_manager import OperationsManager
    from aural.pipeline import AuralPipeline

    c = make(tmp_path)
    person = {"name": "Asha Rao", "linkedin_url": URL}
    pid = c.post("/api/people", json=person, headers=H).json()["person_id"]
    ops = OperationsManager(AuralPipeline(Settings.from_env(root_dir=tmp_path)).db)
    ops.mark_result(ops.list_operations()[0]["operation_id"], "sent_ui")
    assert c.post(f"/api/people/{pid}/delete", headers=H).status_code == 200
    state = c.get("/api/state").json()
    assert not state["contacts"] and len(state["operations"]) == 1
    c.post("/api/people", json=person, headers=H)
    assert len(c.get("/api/state").json()["contacts"]) == 1
