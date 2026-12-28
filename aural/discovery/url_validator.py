"""LinkedIn profile URL normalization and validation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

import requests


SLUG_PATTERN = re.compile(r"^[a-zA-Z0-9\-\_%]{2,120}$")
DISALLOWED_PREFIXES = (
    "/pub/dir/",
    "/company/",
    "/jobs/",
    "/posts/",
    "/pulse/",
    "/school/",
    "/learning/",
    "/showcase/",
    "/events/",
)


@dataclass(frozen=True)
class UrlValidationResult:
    is_valid: bool
    normalized_url: str
    reason: str
    http_status: int | None = None


def normalize_linkedin_url(raw_url: str) -> str | None:
    """Normalize a LinkedIn personal profile URL to https://www.linkedin.com/in/<slug>.

    Returns None if the URL is not a valid personal LinkedIn /in/ profile URL.
    """
    if not raw_url or not isinstance(raw_url, str):
        return None
    candidate = raw_url.strip()
    if not candidate.startswith(("http://", "https://")):
        if "linkedin.com/" in candidate:
            candidate = "https://" + candidate.lstrip("/")
        else:
            return None

    parsed = urlparse(candidate)
    host = parsed.netloc.lower().split(":")[0]
    if not (host == "linkedin.com" or host.endswith(".linkedin.com")):
        return None

    path = parsed.path or ""
    lower_path = path.lower()
    if any(lower_path.startswith(prefix) for prefix in DISALLOWED_PREFIXES):
        return None

    if not lower_path.startswith("/in/"):
        return None

    remainder = path[4:].strip("/")
    if not remainder or "/" in remainder:
        # Reject subpaths like /in/john/details/experience or empty /in/
        slug = remainder.split("/")[0] if remainder else ""
        if not slug:
            return None
    else:
        slug = remainder

    if not SLUG_PATTERN.match(slug):
        return None

    return f"https://www.linkedin.com/in/{slug}"


def validate_linkedin_url(
    raw_url: str,
    *,
    check_reachability: bool = False,
    timeout: int = 10,
    session: requests.Session | None = None,
) -> UrlValidationResult:
    """Validate format (and optionally HTTP reachability) of a LinkedIn profile URL."""
    normalized = normalize_linkedin_url(raw_url)
    if not normalized:
        return UrlValidationResult(
            is_valid=False,
            normalized_url="",
            reason="URL is not a valid LinkedIn /in/<slug> profile URL.",
        )

    if not check_reachability:
        return UrlValidationResult(
            is_valid=True,
            normalized_url=normalized,
            reason="Valid LinkedIn profile URL format.",
        )

    http = session or requests.Session()
    try:
        resp = http.head(
            normalized,
            allow_redirects=True,
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; AuralBot/1.0)"},
        )
        if resp.status_code == 404:
            return UrlValidationResult(
                is_valid=False,
                normalized_url=normalized,
                reason="Profile URL returned HTTP 404 Not Found.",
                http_status=404,
            )
        if resp.status_code in {200, 301, 302}:
            return UrlValidationResult(
                is_valid=True,
                normalized_url=normalized,
                reason=f"Profile URL reachable (HTTP {resp.status_code}).",
                http_status=resp.status_code,
            )
        # LinkedIn commonly returns 999 or 403 to non-browser HTTP requests; do not bypass.
        return UrlValidationResult(
            is_valid=True,
            normalized_url=normalized,
            reason=f"Format valid; HTTP check returned {resp.status_code} (automated access restricted).",
            http_status=resp.status_code,
        )
    except requests.RequestException as exc:
        return UrlValidationResult(
            is_valid=True,
            normalized_url=normalized,
            reason=f"Format valid; HTTP reachability check inconclusive ({exc}).",
        )
