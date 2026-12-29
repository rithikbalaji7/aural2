"""Send the three explicitly listed LinkedIn messages through an existing CDP session.

This script uses fixed UI waits, verifies each profile and recipient, and records a
send attempt before clicking Send so a rerun will not retry that message.
"""

from __future__ import annotations

import csv
import re
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright


CDP_URL = "http://127.0.0.1:9222"
ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "linkedin_named_message_results.csv"
SCREENSHOTS = ROOT / "screenshots"
FIELDS = [
    "timestamp_local",
    "step",
    "status",
    "target_name",
    "target_url",
    "message_text",
    "details",
    "message_submission",
    "delivery_status",
    "screenshot",
]
TARGETS = [
    (
        "Naguru Kethan Kumar Reddy",
        "https://www.linkedin.com/in/naguru-kethan-kumar-reddy-1487833a4",
        "Hi Naguru, hope you're doing well!",
    ),
    (
        "salasha v",
        "https://www.linkedin.com/in/salashav",
        "Hi salasha, hope you're doing well!",
    ),
    (
        "Nirandev C M",
        "https://www.linkedin.com/in/nirandev-c-m-58258a340",
        "Hi Nirandev, hope you're doing well!",
    ),
]


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def prior_attempts() -> set[tuple[str, str]]:
    if not RESULTS.exists():
        return set()
    with RESULTS.open("r", newline="", encoding="utf-8-sig") as handle:
        return {
            (row.get("target_url", ""), row.get("message_text", ""))
            for row in csv.DictReader(handle)
            if row.get("step") == "send_message"
            and row.get("message_submission") in {"send_attempt_recorded", "visible_in_conversation"}
        }


def record(**values: str) -> None:
    RESULTS.parent.mkdir(exist_ok=True)
    exists = RESULTS.exists()
    with RESULTS.open("a", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        if not exists or RESULTS.stat().st_size == 0:
            writer.writeheader()
        writer.writerow({field: values.get(field, "") for field in FIELDS})


def capture(page: Page, tag: str) -> str:
    SCREENSHOTS.mkdir(exist_ok=True)
    filename = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{tag}.png"
    page.screenshot(path=str(SCREENSHOTS / filename), full_page=False, timeout=30000)
    return str(Path("screenshots") / filename)


def is_security_prompt(page: Page) -> bool:
    body = page.locator("body").inner_text(timeout=4000).lower()
    return any(
        marker in body
        for marker in (
            "captcha",
            "security verification",
            "verify your identity",
            "unusual activity",
            "we need to verify",
        )
    )


def log(
    step: str,
    status: str,
    name: str,
    url: str,
    message: str,
    details: str,
    *,
    submission: str = "not_attempted",
    delivery: str = "not_assessed",
    screenshot: str = "",
) -> None:
    record(
        timestamp_local=now(),
        step=step,
        status=status,
        target_name=name,
        target_url=url,
        message_text=message,
        details=details,
        message_submission=submission,
        delivery_status=delivery,
        screenshot=screenshot,
    )


def send_to(page: Page, name: str, url: str, message: str) -> str:
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(1200)  # Fixed page-settle wait.
    if is_security_prompt(page):
        image = capture(page, "named_security_prompt")
        log("open_profile", "stopped_security_prompt", name, page.url, message,
            "LinkedIn displayed a security or verification prompt; no message was sent.",
            screenshot=image)
        return "stopped"

    # LinkedIn's current profile layout may not expose an h1; title and visible
    # page text provide a stable identity check instead.
    page_title = page.title()
    body_start = page.locator("body").inner_text(timeout=4000)[:2500]
    identity_text = f"{page_title}\n{body_start}"
    if name.casefold() not in identity_text.casefold():
        image = capture(page, "named_profile_mismatch")
        log("verify_profile", "stopped_name_mismatch", name, page.url, message,
            f"Expected {name}; profile title was {page_title!r}. No message was sent.",
            screenshot=image)
        return "stopped"
    image = capture(page, "named_profile")
    log("verify_profile", "success", name, page.url, message,
        f"Verified profile title and visible text: {page_title}.", screenshot=image)

    message_control = page.get_by_role("button", name="Message", exact=True)
    if message_control.count() == 0:
        message_control = page.get_by_role("link", name="Message", exact=True)
    if message_control.count() != 1 or not message_control.is_visible():
        log("open_composer", "stopped_ambiguous_message_control", name, page.url, message,
            f"Expected one visible Message control; found {message_control.count()}.")
        return "stopped"
    # LinkedIn opens a full compose route from this link. Do not let click()
    # block on the SPA navigation; wait for the resulting compose document.
    message_control.click(no_wait_after=True)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(1200)

    # Only visible boxes: LinkedIn pages can contain hidden ones that come first.
    boxes = page.locator("div[contenteditable='true']:visible, textarea:visible")
    boxes.first.wait_for(state="visible", timeout=30000)
    if boxes.count() != 1:
        log("open_composer", "stopped_ambiguous_composer", name, page.url, message,
            f"Expected one message box; found {boxes.count()}. Close other chats. No message was sent.")
        return "stopped"
    composer = boxes.first
    page.wait_for_timeout(700)  # Fixed composer-settle wait.
    if is_security_prompt(page):
        image = capture(page, "named_security_prompt")
        log("open_composer", "stopped_security_prompt", name, page.url, message,
            "LinkedIn displayed a security or verification prompt; no message was sent.",
            screenshot=image)
        return "stopped"

    # The recipient's name can load after the message box, so wait for it.
    for _ in range(30):
        compose_text = page.locator("body").inner_text(timeout=4000).casefold()
        if name.casefold() in compose_text:
            break
        page.wait_for_timeout(500)
    if name.casefold() not in compose_text:
        image = capture(page, "named_recipient_mismatch")
        log("verify_recipient", "stopped_recipient_mismatch", name, page.url, message,
            "The expected recipient name was not visible in the compose view; no message was sent.",
            screenshot=image)
        return "stopped"

    try:
        prepared = composer.input_value()
    except Exception:
        prepared = composer.inner_text()
    if prepared.strip() and prepared.strip() != message:
        log("prepare_message", "stopped_draft_mismatch", name, page.url, message,
            "The composer already contains different text; no message was sent.")
        return "stopped"
    if not prepared.strip():
        # Skip only when the exact text is in the conversation and not in the composer.
        existing = page.get_by_text(message, exact=True)
        if existing.count() and existing.first.is_visible():
            image = capture(page, "named_duplicate_skipped")
            log("duplicate_check", "skipped_existing_message", name, page.url, message,
                "Exact message text already appears outside the empty composer; no send was attempted.",
                submission="already_present", screenshot=image)
            return "skipped"
        composer.fill(message)
        try:
            prepared = composer.input_value()
        except Exception:
            prepared = composer.inner_text()
    if prepared.strip() != message:
        log("prepare_message", "stopped_text_mismatch", name, page.url, message,
            "Could not confirm the exact requested message in the composer; no send was attempted.")
        return "stopped"
    image = capture(page, "named_message_prepared")
    log("prepare_message", "success", name, page.url, message,
        "Prepared the exact requested message for the verified recipient.", screenshot=image)

    send_button = page.get_by_role("button", name="Send", exact=True)
    if send_button.count() != 1 or not send_button.is_visible() or not send_button.is_enabled():
        log("send_message", "stopped_ambiguous_send_control", name, page.url, message,
            f"Expected one enabled Send button; found {send_button.count()}.")
        return "stopped"

    # Persist the one-shot guard before the click. An uncertain click is never retried.
    log("send_message", "send_attempt_recorded", name, page.url, message,
        "Recorded the one send attempt immediately before clicking Send.",
        submission="send_attempt_recorded", delivery="not_confirmed")
    send_button.click()
    page.wait_for_timeout(3000)  # Fixed UI-settle wait; no randomized movement or retry.
    image = capture(page, "named_after_send")
    body = page.locator("body").inner_text(timeout=4000)
    try:
        composer_value = composer.input_value()
    except Exception:
        try:
            composer_value = composer.inner_text()
        except Exception:
            composer_value = ""
    if message in body and not composer_value.strip():
        log("observe_message", "message_visible_in_conversation", name, page.url, message,
            "The message appeared in the conversation after the composer cleared. Recipient delivery/read status is not independently confirmed.",
            submission="visible_in_conversation", delivery="not_independently_confirmed",
            screenshot=image)
        return "sent_ui"
    log("observe_message", "submission_unconfirmed", name, page.url, message,
        "Send was clicked once, but interface completion was not confirmed. No retry was made.",
        submission="send_attempt_recorded", delivery="not_confirmed", screenshot=image)
    return "uncertain"


def main() -> int:
    attempted = prior_attempts()
    remaining = [target for target in TARGETS if (target[1], target[2]) not in attempted]
    if not remaining:
        print("All three messages already have recorded send attempts; stopping to prevent duplicates.")
        return 0

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(CDP_URL)
            contexts = browser.contexts
            if not contexts:
                raise RuntimeError("CDP connected, but no Chrome context is available.")
            pages = [page for page in contexts[0].pages if "linkedin.com" in page.url.lower()]
            if not pages:
                raise RuntimeError("No LinkedIn tab found in the attached Chrome session.")
            page = pages[0]
            page.set_default_timeout(10000)
            print(f"Attached to {page.url}")
            for name, url, message in remaining:
                print(f"Processing {name}")
                result = send_to(page, name, url, message)
                print(f"{name}: {result}")
                if result in {"stopped", "uncertain"}:
                    return 1
    except (Exception,) as exc:
        print(f"Stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
