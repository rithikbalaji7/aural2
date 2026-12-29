"""Local web dashboard. Run: python -m aural.ui.dashboard"""
import csv, os, shutil, subprocess, tempfile, threading
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

import requests
import linkedin_send_messages as send_log
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from aural.discovery.url_validator import normalize_linkedin_url
from aural.messaging.message_sender import MessageSender
from aural.pipeline import AuralPipeline
from aural.scheduler.weekend_scheduler import WeekendScheduler
from config.settings import get_settings


def create_app(settings=None):
    s = settings or get_settings()
    p = AuralPipeline(s)
    people, messages, ops = p.people_manager, p.message_manager, p.operations_manager
    scheduler = WeekendScheduler(s)
    lock = threading.Lock()  # one change at a time, so nothing edits mid-send
    job = {"running": False, "result": None, "error": ""}
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def same_page_only(request: Request, call_next):
        # Other websites can't set this header, so they can't trigger sends.
        if request.method == "POST" and request.headers.get("x-aural") != "1":
            return JSONResponse({"detail": "Forbidden"}, 403)
        return await call_next(request)

    for exc, code in ((ValueError, 400), (KeyError, 404), (RuntimeError, 502)):
        app.add_exception_handler(exc, lambda r, e, c=code: JSONResponse({"detail": str(e)}, c))

    def locked(fn):
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Another task is running. Try again when it finishes.")
        try:
            return fn()
        finally:
            lock.release()

    def pending(mid):
        m = messages.get_message(mid)
        if not m:
            raise KeyError(f"Unknown message: {mid}")
        if m["approval_status"] != "pending_review":
            raise HTTPException(409, "This message is no longer awaiting review.")

    def chrome_ok():
        try:
            return requests.get(s.cdp_url.rstrip("/") + "/json/version", timeout=1.5).ok
        except requests.RequestException:
            return False

    @app.post("/api/chrome")
    def open_chrome():
        if chrome_ok():
            return {"already_open": True}
        tail = Path("Google", "Chrome", "Application", "chrome.exe")
        paths = [Path(os.environ[k]) / tail for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if k in os.environ]
        paths.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        exe = next((str(x) for x in paths if x.exists()), None) or shutil.which("google-chrome")
        if not exe:
            raise HTTPException(404, "Google Chrome was not found on this computer.")
        # Separate profile, kept outside the repo so the login is never committed.
        subprocess.Popen([exe, f"--remote-debugging-port={urlparse(s.cdp_url).port or 9222}",
                          f"--user-data-dir={Path.home() / '.aural-chrome'}", "https://www.linkedin.com/feed/"])
        return {"started": True}

    NAME_STOPS = ("stopped_name_mismatch", "stopped_recipient_mismatch")

    def last_stop(op):
        if op["status"] != "stopped_security_prompt" or not send_log.RESULTS.exists():
            return {}
        with send_log.RESULTS.open(newline="", encoding="utf-8-sig") as f:
            rows = [r for r in csv.DictReader(f) if r["target_name"] == op["person_name"]
                    and r["message_text"] == op["message_content"]]
        return rows[-1] if rows else {}

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).with_name("dashboard.html"))

    @app.get("/api/state")
    def state():
        by_id = {x["person_id"]: x for x in people.list_people()}
        return {
            "contacts": [x for x in by_id.values() if x["verification_status"] != "deleted"],
            "uncertain": people.get_uncertain_matches(),
            "pending": [{**by_id.get(m["person_id"], {}), **m} for m in messages.list_messages("pending_review")],
            "operations": [{**o, "stop": last_stop(o).get("status", ""), "detail": last_stop(o).get("details", "")}
                           for o in ops.list_operations()],
            "history": ops.get_execution_history(),
            "runs": scheduler.list_runs(),
            "reports": [{"name": f.name, "text": f.read_text(encoding="utf-8")}
                        for f in sorted(s.logs_dir.glob("weekend_report_*.md"), reverse=True)[:10]],
            "sent_today": ops.count_sends_today(),
            "cap": s.linkedin_max_sends_per_day,
            "chrome": chrome_ok(),
            "job": job,
        }

    @app.post("/api/people")
    def add(d: dict = Body(...)):
        name = str(d.get("name", "")).strip()
        if not name:
            raise ValueError("Name is required.")
        raw = str(d.get("linkedin_url", "")).strip()
        url = normalize_linkedin_url(raw)
        if raw and not url:
            raise ValueError("Paste a LinkedIn profile URL containing /in/.")
        def run():
            person = people.add_person(
                name, *(str(d.get(k, "")) for k in ("company", "job_title", "additional_context")))
            if person["verification_status"] == "deleted":  # added again, so show it again
                with p.db.connect() as conn:
                    conn.execute("UPDATE people SET verification_status = 'needs_review' WHERE person_id = ?",
                                 (person["person_id"],))
                p.db.export_all_csvs()
            if not url:
                return person
            if any(x["linkedin_url"] == url and x["person_id"] != person["person_id"] and x["verification_status"] != "deleted" for x in people.list_people()):
                raise HTTPException(409, "Contact saved, but that URL already belongs to someone else.")
            return p.verify_person_and_prepare(person["person_id"], linkedin_url=url)
        return locked(run)

    def import_rows(rows):
        rows = [{(k or "").strip().lower().replace(" ", "_"): (v or "").strip()
                 for k, v in r.items() if k is not None} for r in rows]
        for r in rows:  # LinkedIn's export headings map onto ours
            r["name"] = r.get("name") or f"{r.get('first_name', '')} {r.get('last_name', '')}".strip()
            r["job_title"] = r.get("job_title") or r.get("position", "")
            r["linkedin_url"] = r.get("linkedin_url") or r.get("url", "")
        before = len(people.list_people())
        skipped = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "upload.csv")
            with path.open("w", newline="", encoding="utf-8") as f:
                out = csv.DictWriter(f, ["name", "company", "job_title", "additional_context"], extrasaction="ignore")
                out.writeheader()
                out.writerows(rows)
            p.import_names(path)
        for r in rows:
            if not r["name"]:
                skipped.append("a row with no name")
                continue
            if not r["linkedin_url"]:
                continue
            url = normalize_linkedin_url(r["linkedin_url"])
            if not url:
                skipped.append(f"{r['name']}: URL is not a LinkedIn profile")
                continue
            if any(x["linkedin_url"] == url and x["verification_status"] != "deleted" for x in people.list_people()):
                continue
            person = people.add_person(r["name"], r.get("company", ""), r["job_title"])
            if person["linkedin_url"] and person["verification_status"] != "deleted":
                skipped.append(f"{r['name']}: already saved with another URL")
                continue
            people.update_verification(person["person_id"], "verified", linkedin_url=url,
                                       reasoning="URL from imported CSV.")
        return {"added": len(people.list_people()) - before, "skipped": skipped}

    @app.post("/api/import")
    def import_csv(d: dict = Body(...)):
        lines = str(d.get("csv", "")).lstrip("\ufeff").splitlines()
        # LinkedIn puts a few lines of notes above the header row.
        start = next((i for i, x in enumerate(lines) if x.lower().startswith(("name,", "first name,"))), None)
        if start is None:
            raise ValueError("Unrecognised CSV. The headings should be name,company,job_title,linkedin_url,additional_context.")
        return locked(lambda: import_rows(list(csv.DictReader(lines[start:]))))

    @app.post("/api/pipeline")
    def pipeline():
        return locked(lambda: asdict(p.run_automatic_pipeline()))

    @app.post("/api/weekend")
    def weekend():
        return locked(lambda: scheduler.run_once(force=True))

    @app.post("/api/people/{pid}/delete")
    def delete_person(pid: str):
        def run():
            if not people.get_person(pid):
                raise KeyError(f"Unknown contact: {pid}")
            if any(o["person_id"] == pid for o in ops.get_execution_history()):
                # Hide the contact but keep send records: they block repeats and count towards the daily limit.
                with p.db.connect() as conn:
                    conn.execute("UPDATE messages SET approval_status = 'rejected' WHERE person_id = ? AND message_id IN "
                                 "(SELECT message_id FROM operations WHERE executed_at = '')", (pid,))
                    conn.execute("UPDATE operations SET status = 'cancelled' WHERE person_id = ? AND executed_at = ''", (pid,))
                    conn.execute("UPDATE people SET verification_status = 'deleted' WHERE person_id = ?", (pid,))
                p.db.export_all_csvs()
                return {"deleted": pid}
            with p.db.connect() as conn:
                for table in ("operations", "messages", "discovery_history", "people"):
                    conn.execute(f"DELETE FROM {table} WHERE person_id = ?", (pid,))
            p.db.export_all_csvs()
            return {"deleted": pid}
        return locked(run)

    @app.post("/api/people/{pid}/verify")
    def verify(pid: str, d: dict = Body(...)):
        url = normalize_linkedin_url(str(d.get("linkedin_url", "")))
        if not url:
            raise ValueError("Paste a LinkedIn profile URL containing /in/.")
        if any(x["linkedin_url"] == url and x["person_id"] != pid and x["verification_status"] == "verified"
               for x in people.list_people()):
            raise HTTPException(409, "That URL already belongs to another prospect.")
        return locked(lambda: p.verify_person_and_prepare(pid, linkedin_url=url))

    @app.post("/api/people/{pid}/reject")
    def reject_person(pid: str):
        return locked(lambda: people.update_verification(pid, "rejected"))

    @app.post("/api/messages/{mid}/{action}")
    def message(mid: str, action: str, d: dict = Body({})):
        if action not in ("save", "approve", "reject"):
            raise HTTPException(404)
        def run():
            pending(mid)
            if action != "reject" and "content" in d:
                messages.update_message_content(mid, str(d["content"]))
            if action == "approve":
                return p.approve_message(mid)
            if action == "reject":
                return p.reject_message(mid)
            return messages.get_message(mid)
        return locked(run)

    @app.post("/api/operations/{op_id}/retry")
    def retry(op_id: str, d: dict = Body({})):
        def run():
            op = next((o for o in ops.list_operations() if o["operation_id"] == op_id), None)
            if not op:
                raise KeyError(f"Unknown operation: {op_id}")
            # Only the message-box timeout is certain to have happened before Send was clicked.
            if (people.get_person(op["person_id"]) or {}).get("verification_status") == "deleted":
                raise HTTPException(409, "This contact was deleted.")
            error = op["last_error"]
            box_timeout = op["status"] == "failed" and "Locator.wait_for" in error and "contenteditable" in error
            if not box_timeout and last_stop(op).get("status") not in NAME_STOPS:
                raise HTTPException(409, "This one can't be retried safely. Check the chat on LinkedIn.")
            name = str(d.get("name", "")).strip()
            if name:
                with p.db.connect() as conn:
                    for table in ("people", "operations"):
                        column = "name" if table == "people" else "person_name"
                        conn.execute(f"UPDATE {table} SET {column} = ? WHERE person_id = ?", (name, op["person_id"]))
                p.db.export_all_csvs()
            return ops.mark_result(op_id, "approved", executed_at="")
        return locked(run)

    @app.post("/api/drafts")
    def drafts(d: dict = Body(...)):
        template = str(d.get("template", "")).strip()
        if not template:
            raise ValueError("Write the message first.")
        def run():
            out = {"added": 0, "skipped": []}
            contacted = {o["person_id"] for o in ops.get_execution_history()}
            approved = {m["person_id"] for m in messages.list_messages("approved")}
            waiting = {m["person_id"]: m for m in messages.list_messages("pending_review")}
            for pid in d.get("person_ids", []):
                x = people.get_person(str(pid))
                if not x:
                    continue
                history = sorted((o for o in ops.list_operations() if o["person_id"] == pid), key=lambda o: o["operation_id"])
                # A follow-up is only for someone whose last message was confirmed sent.
                follow_up = bool(d.get("again")) and bool(history) and history[-1]["status"] == "sent_ui"
                blocked = (pid in contacted or pid in approved) and not follow_up and pid not in waiting
                if blocked or x["verification_status"] != "verified" or not x["linkedin_url"]:
                    why = ("has no verified LinkedIn URL" if x["verification_status"] != "verified" or not x["linkedin_url"]
                           else "already sent. Tick the follow-up box to send a new message" if history and history[-1]["status"] == "sent_ui"
                           else "has a message already approved or needing a check on LinkedIn")
                    out["skipped"].append(f"{x['name']}: {why}")
                    continue
                text = template.replace("{name}", x["name"].split()[0]).replace("{company}", x["company"] or "your company")
                if any(o["message_content"] == text and o["status"] == "sent_ui" for o in history):
                    out["skipped"].append(f"{x['name']}: already received this exact message")
                    continue
                if follow_up and pid not in waiting:
                    for m in messages.list_messages("approved"):
                        if m["person_id"] == pid:
                            messages.set_approval_status(m["message_id"], "superseded")
                if pid in waiting:
                    messages.update_message_content(waiting[pid]["message_id"], text)
                else:
                    msg, _ = messages.create_message(person_id=pid, linkedin_url=x["linkedin_url"], message_content=text)
                    ops.create_operation_for_message(msg["message_id"])
                out["added"] += 1
            return out
        return locked(run)

    @app.post("/api/send")
    def send(d: dict = Body(...)):
        sender = MessageSender(s)
        if d.get("dry_run", True):
            return locked(lambda: asdict(sender.execute_approved_operations(dry_run=True)))
        if not chrome_ok():
            raise HTTPException(503, "Chrome is not connected. Nothing was sent.")
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Another task is running.")
        job.update(running=True, result=None, error="")
        def work():
            try:
                job["result"] = asdict(sender.execute_approved_operations())
            except Exception as e:
                job["error"] = f"{type(e).__name__}: {e}"
            finally:
                job["running"] = False
                lock.release()
        threading.Thread(target=work).start()
        return {"started": True}

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="127.0.0.1", port=8000)
