"""Aural — Autonomous AI-Powered LinkedIn Prospect Discovery and Messaging System."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from aural.messaging.message_sender import MessageSender
from aural.pipeline import AuralPipeline
from aural.scheduler.weekend_scheduler import WeekendScheduler
from aural.ui.approval_window import launch_approval_window
from config.logging_config import setup_logging
from config.settings import get_settings


def _print_header(title: str) -> None:
    print(f"\n=== {title} ===")


def _view_people(pipeline: AuralPipeline, *, urls_only: bool = False) -> None:
    people = pipeline.people_manager.list_people()
    if not people:
        print("No people in database yet.")
        return
    if urls_only:
        _print_header("Discovered LinkedIn URLs")
        for p in people:
            url = p["linkedin_url"] or "(not discovered)"
            print(
                f"{p['person_id']} | {p['name']} | {url} "
                f"| conf={p['confidence_score']:.2f} | {p['verification_status']}"
            )
    else:
        _print_header("Discovered People")
        for p in people:
            print(
                f"{p['person_id']} | {p['name']} | {p['company'] or '-'} | "
                f"{p['job_title'] or '-'} | {p['linkedin_url'] or '-'} | "
                f"conf={p['confidence_score']:.2f} | {p['verification_status']}"
            )


def _view_messages(pipeline: AuralPipeline) -> None:
    msgs = pipeline.message_manager.list_messages()
    if not msgs:
        print("No generated messages yet.")
        return
    _print_header("Generated Messages")
    for m in msgs:
        print(
            f"{m['message_id']} | {m['person_id']} | {m['approval_status']} | "
            f"{m['linkedin_url']}\n    \"{m['message_content']}\""
        )


def _view_operations(pipeline: AuralPipeline) -> None:
    ops = pipeline.operations_manager.list_operations()
    if not ops:
        print("No operations yet.")
        return
    _print_header("Messaging Operations")
    for op in ops:
        print(
            f"{op['operation_id']} | {op['person_id']} ({op['person_name']}) | "
            f"{op['message_id']} | status={op['status']} | {op['linkedin_url']}"
        )


def _view_execution_history(pipeline: AuralPipeline) -> None:
    history = pipeline.operations_manager.get_execution_history()
    if not history:
        print("No execution history recorded yet.")
        return
    _print_header("Execution History")
    for row in history:
        print(
            f"{row['operation_id']} | {row['person_name']} | status={row['status']} | "
            f"executed_at={row['executed_at'] or '-'} | {row['linkedin_url']}"
        )
        if row.get("last_error"):
            print(f"    note: {row['last_error']}")


def _view_weekend_reports(scheduler: WeekendScheduler) -> None:
    runs = scheduler.list_runs()
    if not runs:
        print("No weekend runs recorded yet.")
        return
    _print_header("Weekend Execution Reports")
    for r in runs:
        print(
            f"{r['run_id']} | status={r['status']} | checkpoint={r['last_checkpoint']} | "
            f"started={r['started_at']} | report={r['report_path'] or '-'}"
        )


def _review_uncertain_interactive(pipeline: AuralPipeline) -> None:
    uncertain = pipeline.people_manager.get_uncertain_matches()
    if not uncertain:
        print("No uncertain matches to review.")
        return
    _print_header("Review Uncertain Matches")
    for p in uncertain:
        print(
            f"\n{p['person_id']} | {p['name']} ({p['job_title'] or '-'} @ {p['company'] or '-'})\n"
            f"  Candidate URL: {p['linkedin_url'] or '(none)'}\n"
            f"  Confidence:    {p['confidence_score']:.2f} ({p['verification_status']})\n"
            f"  Reasoning:     {p['match_reasoning']}"
        )
        choice = input("Action [a=approve, u=enter/update URL, r=reject, s=skip]: ").strip().lower()
        if choice == "a":
            if not p["linkedin_url"]:
                print("Cannot approve without a LinkedIn URL. Use 'u' to supply one.")
                continue
            pipeline.verify_person_and_prepare(p["person_id"])
            print(f"Verified {p['person_id']} and prepared message/operation.")
        elif choice == "u":
            new_url = input("Enter LinkedIn /in/ URL: ").strip()
            try:
                pipeline.verify_person_and_prepare(p["person_id"], linkedin_url=new_url)
                print(f"Updated & verified {p['person_id']}.")
            except ValueError as exc:
                print(f"Invalid URL: {exc}")
        elif choice == "r":
            pipeline.people_manager.update_verification(p["person_id"], "rejected")
            print(f"Marked {p['person_id']} as rejected.")


def _approve_messages_interactive(pipeline: AuralPipeline) -> None:
    pending = pipeline.message_manager.list_messages(approval_status="pending_review")
    if not pending:
        print("No messages pending review.")
        return
    _print_header("Approve Messages")
    for m in pending:
        person = pipeline.people_manager.get_person(m["person_id"]) or {}
        print(
            f"\n{m['message_id']} -> {person.get('name', m['person_id'])} ({m['linkedin_url']})\n"
            f"  Message: \"{m['message_content']}\""
        )
        choice = input("Action [a=approve, e=edit & approve, r=reject, s=skip]: ").strip().lower()
        if choice == "a":
            pipeline.approve_message(m["message_id"])
            print(f"Approved {m['message_id']} and linked operation.")
        elif choice == "e":
            edited = input("New message text: ").strip()
            if edited:
                pipeline.message_manager.update_message_content(m["message_id"], edited)
                pipeline.approve_message(m["message_id"])
                print(f"Updated & approved {m['message_id']}.")
        elif choice == "r":
            pipeline.reject_message(m["message_id"])
            print(f"Rejected {m['message_id']}.")


def _run_interactive_menu(pipeline: AuralPipeline, sender: MessageSender, scheduler: WeekendScheduler) -> int:
    menu = """
Aural — LinkedIn Prospect Discovery & Messaging
 1. Import names from input_names.csv
 2. Start discovery manually (by person_id or all pending)
 3. Run automatic discovery (import + discover + generate messages + create operations)
 4. View discovered people
 5. View LinkedIn URLs
 6. View generated messages
 7. Review uncertain matches
 8. View operations
 9. Approve messages
10. Execute approved operations (LinkedIn CDP)
11. View execution history
12. View weekend reports
13. Run weekend automation now (force)
 0. Exit
"""
    while True:
        print(menu)
        choice = input("Select an option: ").strip()
        if choice == "0":
            return 0
        elif choice == "1":
            csv_in = input("CSV path (Enter for default data/input_names.csv): ").strip()
            s = pipeline.import_names(Path(csv_in) if csv_in else None)
            print(f"Imported: added={s.added}, updated={s.updated}, unchanged={s.unchanged}, skipped={s.skipped_invalid}")
        elif choice == "2":
            pid = input("Enter person_id (or Enter for all pending): ").strip()
            if pid:
                res = pipeline.discover_person(pid)
                print(f"{res['person_id']}: {res['linkedin_url'] or '-'} ({res['verification_status']}, conf={res['confidence_score']:.2f})")
            else:
                results = pipeline.discover_pending()
                print(f"Discovered {len(results)} pending people.")
        elif choice == "3":
            s = pipeline.run_automatic_pipeline()
            print(
                f"Pipeline complete: added={s.import_summary.added}, "
                f"discovered={s.discovered_count}, verified={s.verified_count}, "
                f"needs_review={s.needs_review_count}, not_found={s.not_found_count}, "
                f"messages={s.messages_created}, operations={s.operations_created}"
            )
            if s.errors:
                print("Errors:")
                for err in s.errors:
                    print(f"  - {err}")
            if pipeline.message_manager.list_messages(approval_status="pending_review"):
                print("Opening fast approval window...")
                res = launch_approval_window(pipeline)
                print(f"Approval window closed: approved={res.approved_count}, rejected={res.rejected_count}")
        elif choice == "4":
            _view_people(pipeline, urls_only=False)
        elif choice == "5":
            _view_people(pipeline, urls_only=True)
        elif choice == "6":
            _view_messages(pipeline)
        elif choice == "7":
            _review_uncertain_interactive(pipeline)
        elif choice == "8":
            _view_operations(pipeline)
        elif choice == "9":
            use_gui = input("Open fast approval window? [Y/n]: ").strip().lower()
            if use_gui in ("", "y", "yes"):
                res = launch_approval_window(pipeline)
                print(f"Approved={res.approved_count}, rejected={res.rejected_count}")
            else:
                _approve_messages_interactive(pipeline)
        elif choice == "10":
            dry = input("Dry run only? [y/N]: ").strip().lower() == "y"
            res = sender.execute_approved_operations(dry_run=dry)
            print(
                f"Execution summary: attempted={res.attempted}, sent_ui={res.sent_ui}, "
                f"skipped={res.skipped_duplicate}, stopped={res.stopped}, "
                f"uncertain={res.uncertain}, failed={res.failed}"
            )
        elif choice == "11":
            _view_execution_history(pipeline)
        elif choice == "12":
            _view_weekend_reports(scheduler)
        elif choice == "13":
            report = scheduler.run_once(force=True)
            print(f"Weekend report generated: {report.get('report_path')}")
        else:
            print("Invalid selection.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Aural LinkedIn Prospect Discovery & Messaging")
    sub = parser.add_subparsers(dest="command")

    imp = sub.add_parser("import", help="Import names from CSV")
    imp.add_argument("--csv", type=Path, default=None, help="Path to CSV file")

    run_cmd = sub.add_parser("run", help="Run full automatic discovery, message generation, and operation creation")
    run_cmd.add_argument("--no-ui", action="store_true", help="Do not open the approval window after discovery")

    sub.add_parser("approve-ui", help="Open the fast approval window for pending messages")

    disc = sub.add_parser("discover", help="Run discovery for pending people or a specific person_id")
    disc.add_argument("--person-id", default="", help="Specific person_id to discover")

    sub.add_parser("people", help="View discovered people")
    sub.add_parser("urls", help="View discovered LinkedIn URLs")
    sub.add_parser("messages", help="View generated messages")
    sub.add_parser("operations", help="View messaging operations")
    sub.add_parser("history", help="View execution history")

    app = sub.add_parser("approve-message", help="Approve a message by message_id")
    app.add_argument("message_id", help="Message ID (e.g., MSG-0001)")

    exe = sub.add_parser("execute", help="Execute approved operations via LinkedIn CDP")
    exe.add_argument("--dry-run", action="store_true", help="Preview eligible operations without sending")

    wk = sub.add_parser("weekend", help="Run or start the weekend scheduler")
    wk.add_argument("--force", action="store_true", help="Run even if today is not a weekend")
    wk.add_argument("--daemon", action="store_true", help="Run persistent scheduler loop")
    wk.add_argument("--reports", action="store_true", help="List weekend reports")

    return parser


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    setup_logging(settings.logs_dir)
    pipeline = AuralPipeline(settings)
    sender = MessageSender(settings, db=pipeline.db)
    scheduler = WeekendScheduler(settings, pipeline=pipeline)

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        return _run_interactive_menu(pipeline, sender, scheduler)
    if args.command == "import":
        s = pipeline.import_names(args.csv)
        print(f"Imported: added={s.added}, updated={s.updated}, unchanged={s.unchanged}")
        return 0
    if args.command == "run":
        s = pipeline.run_automatic_pipeline()
        print(
            f"Done: added={s.import_summary.added}, discovered={s.discovered_count}, "
            f"verified={s.verified_count}, needs_review={s.needs_review_count}, "
            f"messages={s.messages_created}, operations={s.operations_created}"
        )
        if not args.no_ui and pipeline.message_manager.list_messages(approval_status="pending_review"):
            res = launch_approval_window(pipeline)
            print(f"Approval window: approved={res.approved_count}, rejected={res.rejected_count}")
        return 0 if not s.errors else 1
    if args.command == "approve-ui":
        res = launch_approval_window(pipeline)
        print(f"Approved={res.approved_count}, rejected={res.rejected_count}")
        return 0
    if args.command == "discover":
        if args.person_id:
            res = pipeline.discover_person(args.person_id)
            print(f"{res['person_id']}: {res['linkedin_url']} ({res['verification_status']})")
        else:
            res = pipeline.discover_pending()
            print(f"Discovered {len(res)} people.")
        return 0
    if args.command == "people":
        _view_people(pipeline, urls_only=False)
        return 0
    if args.command == "urls":
        _view_people(pipeline, urls_only=True)
        return 0
    if args.command == "messages":
        _view_messages(pipeline)
        return 0
    if args.command == "operations":
        _view_operations(pipeline)
        return 0
    if args.command == "history":
        _view_execution_history(pipeline)
        return 0
    if args.command == "approve-message":
        pipeline.approve_message(args.message_id)
        print(f"Approved {args.message_id}.")
        return 0
    if args.command == "execute":
        res = sender.execute_approved_operations(dry_run=args.dry_run)
        print(
            f"Execution: attempted={res.attempted}, sent_ui={res.sent_ui}, "
            f"skipped={res.skipped_duplicate}, stopped={res.stopped}, uncertain={res.uncertain}"
        )
        return 0 if res.stopped == 0 and res.failed == 0 else 1
    if args.command == "weekend":
        if args.reports:
            _view_weekend_reports(scheduler)
            return 0
        if args.daemon:
            scheduler.start_daemon()
            return 0
        report = scheduler.run_once(force=args.force)
        print(report)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
