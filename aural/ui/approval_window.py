"""Separate desktop approval window with red Accept/Approve buttons for fast review."""

from __future__ import annotations

import logging
import tkinter as tk
from dataclasses import dataclass
from tkinter import messagebox, ttk
from typing import Any

from aural.pipeline import AuralPipeline

logger = logging.getLogger("aural.ui.approval_window")

RED_BG = "#dc2626"
RED_ACTIVE_BG = "#b91c1c"
CARD_BG = "#ffffff"
WINDOW_BG = "#f8fafc"
TEXT_PRIMARY = "#0f172a"
TEXT_MUTED = "#475569"


@dataclass
class ApprovalResult:
    approved_count: int = 0
    rejected_count: int = 0


class ApprovalController:
    """Testable controller backing the Tkinter approval window."""

    def __init__(self, pipeline: AuralPipeline) -> None:
        self.pipeline = pipeline
        self.result = ApprovalResult()

    def get_pending_items(self) -> list[dict[str, Any]]:
        pending_msgs = self.pipeline.message_manager.list_messages(
            approval_status="pending_review"
        )
        items: list[dict[str, Any]] = []
        for msg in pending_msgs:
            person = self.pipeline.people_manager.get_person(msg["person_id"]) or {}
            items.append(
                {
                    "message_id": msg["message_id"],
                    "person_id": msg["person_id"],
                    "name": person.get("name", msg["person_id"]),
                    "company": person.get("company", ""),
                    "job_title": person.get("job_title", ""),
                    "linkedin_url": msg["linkedin_url"],
                    "message_content": msg["message_content"],
                }
            )
        return items

    def approve_item(self, message_id: str, edited_text: str | None = None) -> None:
        if edited_text is not None:
            cleaned = edited_text.strip()
            existing = self.pipeline.message_manager.get_message(message_id)
            if existing and cleaned and cleaned != existing["message_content"]:
                self.pipeline.message_manager.update_message_content(message_id, cleaned)
        self.pipeline.approve_message(message_id)
        self.result.approved_count += 1

    def reject_item(self, message_id: str) -> None:
        self.pipeline.reject_message(message_id)
        self.result.rejected_count += 1

    def approve_all(self, edits_by_id: dict[str, str] | None = None) -> int:
        items = self.get_pending_items()
        count = 0
        for item in items:
            mid = item["message_id"]
            edited = edits_by_id.get(mid) if edits_by_id else None
            self.approve_item(mid, edited_text=edited)
            count += 1
        return count


def launch_approval_window(pipeline: AuralPipeline) -> ApprovalResult:
    """Open a separate Tkinter window showing pending messages with red Approve buttons."""
    controller = ApprovalController(pipeline)
    items = controller.get_pending_items()
    if not items:
        return controller.result

    root = tk.Tk()
    root.title("Aural — Fast Message Approval")
    root.geometry("820x640")
    root.configure(bg=WINDOW_BG)
    root.lift()
    root.attributes("-topmost", True)
    root.after(300, lambda: root.attributes("-topmost", False))

    # Top bar
    header = tk.Frame(root, bg=WINDOW_BG, padx=16, pady=12)
    header.pack(fill=tk.X)

    status_var = tk.StringVar(value=f"{len(items)} message(s) waiting for approval")
    tk.Label(
        header,
        text="Aural — Review & Approve Messages",
        font=("Segoe UI", 14, "bold"),
        bg=WINDOW_BG,
        fg=TEXT_PRIMARY,
    ).pack(side=tk.LEFT)

    text_widgets: dict[str, tk.Text] = {}
    card_frames: dict[str, tk.Frame] = {}

    def _refresh_status() -> None:
        remaining = len(card_frames)
        status_var.set(f"{remaining} pending | {controller.result.approved_count} approved")
        if remaining == 0:
            messagebox.showinfo(
                "All Done",
                f"Approved {controller.result.approved_count} message(s), "
                f"rejected {controller.result.rejected_count}.",
                parent=root,
            )
            root.destroy()

    def _on_approve_all() -> None:
        edits = {
            mid: widget.get("1.0", tk.END).strip()
            for mid, widget in text_widgets.items()
        }
        controller.approve_all(edits_by_id=edits)
        for frame in list(card_frames.values()):
            frame.destroy()
        card_frames.clear()
        text_widgets.clear()
        _refresh_status()

    approve_all_btn = tk.Button(
        header,
        text="ACCEPT & APPROVE ALL",
        command=_on_approve_all,
        bg=RED_BG,
        fg="white",
        activebackground=RED_ACTIVE_BG,
        activeforeground="white",
        font=("Segoe UI", 10, "bold"),
        relief=tk.FLAT,
        padx=14,
        pady=7,
        cursor="hand2",
    )
    approve_all_btn.pack(side=tk.RIGHT)

    sub_bar = tk.Frame(root, bg=WINDOW_BG, padx=16, pady=2)
    sub_bar.pack(fill=tk.X)
    tk.Label(
        sub_bar,
        textvariable=status_var,
        font=("Segoe UI", 10),
        bg=WINDOW_BG,
        fg=TEXT_MUTED,
    ).pack(side=tk.LEFT)

    # Scrollable container
    container = tk.Frame(root, bg=WINDOW_BG)
    container.pack(fill=tk.BOTH, expand=True, padx=16, pady=10)

    canvas = tk.Canvas(container, bg=WINDOW_BG, highlightthickness=0)
    scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
    scrollable_frame = tk.Frame(canvas, bg=WINDOW_BG)

    scrollable_frame.bind(
        "<Configure>",
        lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
    )
    canvas_window = canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
    canvas.bind(
        "<Configure>",
        lambda e: canvas.itemconfig(canvas_window, width=e.width),
    )
    canvas.configure(yscrollcommand=scrollbar.set)

    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

    def _remove_card(mid: str) -> None:
        frame = card_frames.pop(mid, None)
        text_widgets.pop(mid, None)
        if frame is not None:
            frame.destroy()
        _refresh_status()

    for item in items:
        mid = item["message_id"]
        card = tk.Frame(
            scrollable_frame,
            bg=CARD_BG,
            bd=1,
            relief=tk.SOLID,
            padx=14,
            pady=12,
        )
        card.pack(fill=tk.X, pady=6)
        card_frames[mid] = card

        role_parts = [p for p in (item["job_title"], item["company"]) if p]
        role_str = " @ ".join(role_parts) if role_parts else ""
        title_line = f"{item['name']}" + (f"  ({role_str})" if role_str else "")

        tk.Label(
            card,
            text=title_line,
            font=("Segoe UI", 11, "bold"),
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill=tk.X)

        tk.Label(
            card,
            text=f"{mid}  |  {item['linkedin_url']}",
            font=("Segoe UI", 9),
            bg=CARD_BG,
            fg=TEXT_MUTED,
            anchor="w",
        ).pack(fill=tk.X, pady=(2, 8))

        msg_box = tk.Text(
            card,
            height=3,
            wrap=tk.WORD,
            font=("Segoe UI", 10),
            bg="#f1f5f9",
            fg=TEXT_PRIMARY,
            relief=tk.FLAT,
            padx=8,
            pady=6,
        )
        msg_box.insert("1.0", item["message_content"])
        msg_box.pack(fill=tk.X, pady=(0, 8))
        text_widgets[mid] = msg_box

        btn_row = tk.Frame(card, bg=CARD_BG)
        btn_row.pack(fill=tk.X)

        def _make_approve(message_id: str = mid, widget: tk.Text = msg_box):
            def _handler() -> None:
                controller.approve_item(message_id, edited_text=widget.get("1.0", tk.END))
                _remove_card(message_id)
            return _handler

        def _make_reject(message_id: str = mid):
            def _handler() -> None:
                controller.reject_item(message_id)
                _remove_card(message_id)
            return _handler

        tk.Button(
            btn_row,
            text="ACCEPT & APPROVE",
            command=_make_approve(),
            bg=RED_BG,
            fg="white",
            activebackground=RED_ACTIVE_BG,
            activeforeground="white",
            font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT,
            padx=12,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        tk.Button(
            btn_row,
            text="Reject",
            command=_make_reject(),
            bg="#e2e8f0",
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 9),
            relief=tk.FLAT,
            padx=10,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(8, 0))

    root.mainloop()
    return controller.result
