"""Minimal, single-message LinkedIn browser feasibility check via Chrome CDP."""

from __future__ import annotations

import csv
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright


CDP_URL = "http://localhost:9222"
CONNECTIONS_URL = "https://www.linkedin.com/mynetwork/invite-connect/connections/"
MESSAGE_TEXT = "Hi"
OUTPUT_DIR = Path(__file__).resolve().parent
SCREENSHOT_DIR = OUTPUT_DIR / "screenshots"
CSV_PATH = OUTPUT_DIR / "linkedin_test_results.csv"

FIELDS = [
    "timestamp_local",
    "step",
    "status",
    "details",
    "target_name",
    "target_url",
    "interface_access",
    "message_submission",
    "delivery_status",
    "screenshot",
]


def timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Recorder:
    def __init__(self) -> None:
        self.rows: list[dict[str, str]] = []

    def add(
        self,
        step: str,
        status: str,
        details: str,
        *,
        target_name: str = "",
        target_url: str = "",
        interface_access: str = "not_yet_assessed",
        message_submission: str = "not_attempted",
        delivery_status: str = "not_assessed",
        screenshot: str = "",
    ) -> None:
        self.rows.append(
            {
                "timestamp_local": timestamp(),
                "step": step,
                "status": status,
                "details": details,
                "target_name": target_name,
                "target_url": target_url,
                "interface_access": interface_access,
                "message_submission": message_submission,
                "delivery_status": delivery_status,
                "screenshot": screenshot,
            }
        )
        self.write()

    def write(self) -> None:
        with CSV_PATH.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(self.rows)


def screenshot(page: Page, name: str) -> str:
    SCREENSHOT_DIR.mkdir(exist_ok=True)
    path = SCREENSHOT_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return str(path.relative_to(OUTPUT_DIR))


def security_prompt_visible(page: Page) -> bool:
    # Stop if LinkedIn presents an explicit verification/security checkpoint.
    signals = [
        "captcha",
        "security verification",
        "verify your identity",
        "unusual activity",
        "we need to verify",
    ]
    body = page.locator("body").inner_text(timeout=3000).lower()
    return any(signal in body for signal in signals)


def visible_profile_links(page: Page) -> list[Any]:
    links = page.locator("main a[href*='/in/']")
    found: list[Any] = []
    for index in range(links.count()):
        link = links.nth(index)
        try:
            if link.is_visible() and link.get_attribute("href"):
                found.append(link)
        except Exception:
            continue
    # Prefer the named profile link over its adjacent avatar link, which often has no text.
    named = [link for link in found if (link.inner_text() or "").strip()]
    return named or found


def main() -> int:
    recorder = Recorder()
    target_name = ""
    target_url = ""
    attempted_send = False
    interface_access = "not_confirmed"
    message_submission = "not_attempted"
    delivery_status = "not_assessed"
    page: Page | None = None

    try:
        # A completed or attempted send recorded in this project prevents an accidental rerun.
        if CSV_PATH.exists():
            with CSV_PATH.open("r", newline="", encoding="utf-8-sig") as handle:
                prior_rows = list(csv.DictReader(handle))
            if any(
                row.get("step") == "send_message"
                and row.get("message_submission") not in ("", "not_attempted")
                for row in prior_rows
            ):
                print("A message send was already attempted in this project; stopping to prevent a duplicate.", file=sys.stderr)
                return 3
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(CDP_URL)
            if not browser.contexts:
                raise RuntimeError("CDP connected, but Chrome has no browser context.")
            context = browser.contexts[0]
            linkedin_pages = [p for p in context.pages if "linkedin.com" in p.url.lower()]
            if not linkedin_pages:
                raise RuntimeError("No existing LinkedIn tab found in the attached Chrome session.")
            page = linkedin_pages[0]
            page.set_default_timeout(10000)
            interface_access = "logged_in_tab_attached"
            shot = screenshot(page, "01_logged_in_tab")
            recorder.add("attach_cdp", "success", f"Reused existing LinkedIn tab: {page.url}",
                         interface_access=interface_access, screenshot=shot)

            page.goto(CONNECTIONS_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
            if security_prompt_visible(page):
                shot = screenshot(page, "02_security_prompt")
                recorder.add("connections_page", "stopped_security_prompt",
                             "LinkedIn displayed a security or verification prompt; no further action taken.",
                             interface_access="security_prompt_displayed", screenshot=shot)
                return 2
            shot = screenshot(page, "02_connections")
            recorder.add("connections_page", "success", f"Opened {page.url}",
                         interface_access="connections_page_open", screenshot=shot)

            candidates = visible_profile_links(page)
            if not candidates:
                raise RuntimeError("No visible connection profile link found in the Connections page main area.")
            profile_link = candidates[0]
            target_url = profile_link.get_attribute("href") or ""
            target_name = re.sub(r"\s+", " ", (profile_link.inner_text().strip().splitlines() or [""])[0])
            if not target_name:
                target_name = profile_link.get_attribute("aria-label") or "first visible connection"
            profile_link.click()
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(1000)
            target_url = page.url
            if security_prompt_visible(page):
                shot = screenshot(page, "03_security_prompt")
                recorder.add("open_connection_profile", "stopped_security_prompt",
                             "LinkedIn displayed a security or verification prompt; no message was sent.",
                             target_name=target_name, target_url=target_url,
                             interface_access="security_prompt_displayed", screenshot=shot)
                return 2
            shot = screenshot(page, "03_profile")
            recorder.add("open_connection_profile", "success", "Opened the first visible connection profile.",
                         target_name=target_name, target_url=target_url,
                         interface_access="profile_open", screenshot=shot)

            message_button = page.get_by_role("button", name="Message", exact=True)
            if message_button.count() == 0:
                message_button = page.get_by_role("link", name="Message", exact=True)
            if message_button.count() != 1 or not message_button.is_visible():
                raise RuntimeError(f"Expected exactly one visible Message control; found {message_button.count()}.")
            shot = screenshot(page, "04_message_button")
            recorder.add("inspect_message_button", "success", "Found exactly one visible Message control.",
                         target_name=target_name, target_url=target_url,
                         interface_access="message_button_found", screenshot=shot)
            message_button.click()
            page.wait_for_timeout(800)
            if security_prompt_visible(page):
                shot = screenshot(page, "05_security_prompt")
                recorder.add("open_conversation", "stopped_security_prompt",
                             "LinkedIn displayed a security or verification prompt; no message was sent.",
                             target_name=target_name, target_url=page.url,
                             interface_access="security_prompt_displayed", screenshot=shot)
                return 2

            composer_candidates = page.locator(
                "div[contenteditable='true'][role='textbox'], div[contenteditable='true'], textarea"
            )
            try:
                composer_candidates.first.wait_for(state="visible", timeout=10000)
            except PlaywrightTimeoutError:
                pass
            composer = None
            for index in range(composer_candidates.count()):
                candidate = composer_candidates.nth(index)
                if candidate.is_visible() and candidate.is_enabled():
                    composer = candidate
                    break
            if composer is None:
                raise RuntimeError("Conversation opened, but no visible, enabled message composer was found.")
            shot = screenshot(page, "05_conversation_composer")
            recorder.add("open_conversation", "success", "Conversation and message composer are visible.",
                         target_name=target_name, target_url=page.url,
                         interface_access="composer_open", screenshot=shot)

            composer.fill(MESSAGE_TEXT)
            try:
                prepared_text = composer.input_value()
            except Exception:
                prepared_text = composer.inner_text()
            if prepared_text.strip() != MESSAGE_TEXT:
                raise RuntimeError("Could not confirm the exact test text in the composer; no send was attempted.")
            shot = screenshot(page, "06_message_prepared")
            recorder.add("prepare_message", "success", "Prepared the exact text 'Hi'.",
                         target_name=target_name, target_url=page.url,
                         interface_access="composer_ready", screenshot=shot)

            send_button = page.get_by_role("button", name="Send", exact=True)
            if send_button.count() != 1 or not send_button.is_visible() or not send_button.is_enabled():
                raise RuntimeError(f"Expected exactly one enabled Send button; found {send_button.count()}.")
            # Mark the attempt before the single click so exceptions cannot trigger a retry.
            attempted_send = True
            message_submission = "send_click_attempted_once"
            send_button.click()
            page.wait_for_timeout(3000)
            shot = screenshot(page, "07_after_send")
            visible_text = page.locator("body").inner_text(timeout=3000)
            composer_text = ""
            try:
                composer_text = composer.input_value()
            except Exception:
                try:
                    composer_text = composer.inner_text()
                except Exception:
                    pass
            if MESSAGE_TEXT in visible_text and not composer_text.strip():
                message_submission = "visible_in_conversation_after_one_send"
                delivery_status = "not_independently_confirmed"
                status = "message_visible_in_interface_delivery_unconfirmed"
                details = "Clicked Send once; 'Hi' appeared in the conversation after the composer cleared. Recipient delivery or reading is not independently confirmed."
            else:
                message_submission = "send_click_attempted_once"
                delivery_status = "not_confirmed"
                status = "submission_unconfirmed"
                details = "Clicked Send once, but could not confirm the message in the conversation UI. No retry was made."
            recorder.add("send_message", status, details,
                         target_name=target_name, target_url=page.url,
                         interface_access="conversation_used", message_submission=message_submission,
                         delivery_status=delivery_status, screenshot=shot)
            return 0 if message_submission == "visible_in_conversation_after_one_send" else 1

    except (Exception,) as exc:
        shot = ""
        if page is not None:
            try:
                shot = screenshot(page, "error")
            except Exception:
                pass
        recorder.add("run", "error", f"{type(exc).__name__}: {exc}",
                     target_name=target_name, target_url=target_url,
                     interface_access=interface_access,
                     message_submission=("send_click_attempted_once" if attempted_send else message_submission),
                     delivery_status=("not_confirmed" if attempted_send else delivery_status),
                     screenshot=shot)
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
