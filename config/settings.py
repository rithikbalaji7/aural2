"""Centralized configuration for Aural loaded from environment variables and .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_OUTREACH_INSTRUCTIONS = (
    "Write a concise, warm, natural LinkedIn direct message (2-3 sentences, under 350 characters). "
    "Personalize it using the recipient's name, role, company, and any provided context. "
    "Avoid generic sales clichés, buzzwords, or pushy calls to action."
)

DEFAULT_TEMPLATES = [
    "Hi {first_name}, I noticed your work as {job_title} at {company} and wanted to connect.",
    "Hello {first_name}, hope your week is going well. Given your experience in {job_title} at {company}, I'd love to stay in touch here on LinkedIn.",
]


def load_dotenv(dotenv_path: Path) -> None:
    """Load key=value pairs from a .env file without overriding existing env vars."""
    if not dotenv_path.exists():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    return int(val.strip())


def _env_float(name: str, default: float) -> float:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    return float(val.strip())


@dataclass
class Settings:
    root_dir: Path
    data_dir: Path
    logs_dir: Path
    screenshots_dir: Path
    db_path: Path
    input_names_csv: Path
    people_results_csv: Path
    messages_csv: Path
    operations_csv: Path
    discovery_history_csv: Path

    # Search settings
    search_provider: str = "auto"
    serper_api_key: str = ""
    google_cse_api_key: str = ""
    google_cse_cx: str = ""
    bing_search_api_key: str = ""
    search_max_results: int = 8
    search_timeout_seconds: int = 15

    # LLM settings
    llm_provider: str = "auto"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-3-5-haiku-latest"
    llm_timeout_seconds: int = 30

    # Discovery & matching thresholds
    confidence_auto_verify_threshold: float = 0.78
    confidence_review_threshold: float = 0.45
    check_url_reachability: bool = False

    # Outreach & messaging
    outreach_instructions: str = DEFAULT_OUTREACH_INSTRUCTIONS
    sender_name: str = ""
    message_templates: list[str] = field(default_factory=lambda: list(DEFAULT_TEMPLATES))

    # Weekend scheduler
    weekend_days: tuple[int, ...] = (5, 6)  # 5=Saturday, 6=Sunday
    weekend_run_hour: int = 9
    scheduler_poll_seconds: int = 300

    # LinkedIn CDP
    cdp_url: str = "http://127.0.0.1:9222"
    linkedin_send_delay_min_seconds: int = 20
    linkedin_send_delay_max_seconds: int = 40
    linkedin_max_sends_per_day: int = 25

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls, root_dir: Path | None = None) -> "Settings":
        root = (root_dir or Path(__file__).resolve().parent.parent).resolve()
        load_dotenv(root / ".env")
        data_dir = root / os.getenv("AURAL_DATA_DIR", "data")
        logs_dir = root / os.getenv("AURAL_LOGS_DIR", "logs")
        screenshots_dir = root / os.getenv("AURAL_SCREENSHOTS_DIR", "screenshots")

        weekend_days_raw = os.getenv("AURAL_WEEKEND_DAYS", "5,6")
        weekend_days = tuple(
            int(part.strip())
            for part in weekend_days_raw.split(",")
            if part.strip().isdigit()
        ) or (5, 6)

        templates_env = os.getenv("AURAL_MESSAGE_TEMPLATES", "")
        templates = (
            [t.strip() for t in templates_env.split("||") if t.strip()]
            if templates_env.strip()
            else list(DEFAULT_TEMPLATES)
        )

        settings = cls(
            root_dir=root,
            data_dir=data_dir,
            logs_dir=logs_dir,
            screenshots_dir=screenshots_dir,
            db_path=data_dir / "aural.db",
            input_names_csv=data_dir / "input_names.csv",
            people_results_csv=data_dir / "people_results.csv",
            messages_csv=data_dir / "messages.csv",
            operations_csv=data_dir / "operations.csv",
            discovery_history_csv=data_dir / "discovery_history.csv",
            search_provider=os.getenv("AURAL_SEARCH_PROVIDER", "auto").strip().lower(),
            serper_api_key=os.getenv("SERPER_API_KEY", "").strip(),
            google_cse_api_key=os.getenv("GOOGLE_CSE_API_KEY", "").strip(),
            google_cse_cx=os.getenv("GOOGLE_CSE_CX", "").strip(),
            bing_search_api_key=os.getenv("BING_SEARCH_API_KEY", "").strip(),
            search_max_results=_env_int("AURAL_SEARCH_MAX_RESULTS", 8),
            search_timeout_seconds=_env_int("AURAL_SEARCH_TIMEOUT", 15),
            llm_provider=os.getenv("AURAL_LLM_PROVIDER", "auto").strip().lower(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
            anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-3-5-haiku-latest").strip(),
            llm_timeout_seconds=_env_int("AURAL_LLM_TIMEOUT", 30),
            confidence_auto_verify_threshold=_env_float("AURAL_CONFIDENCE_THRESHOLD", 0.78),
            confidence_review_threshold=_env_float("AURAL_REVIEW_THRESHOLD", 0.45),
            check_url_reachability=_env_bool("AURAL_CHECK_URL_REACHABILITY", False),
            outreach_instructions=os.getenv("AURAL_OUTREACH_INSTRUCTIONS", DEFAULT_OUTREACH_INSTRUCTIONS).strip(),
            sender_name=os.getenv("AURAL_SENDER_NAME", "").strip(),
            message_templates=templates,
            weekend_days=weekend_days,
            weekend_run_hour=_env_int("AURAL_WEEKEND_RUN_HOUR", 9),
            scheduler_poll_seconds=_env_int("AURAL_SCHEDULER_POLL_SECONDS", 300),
            cdp_url=os.getenv("AURAL_CDP_URL", "http://127.0.0.1:9222").strip(),
            linkedin_send_delay_min_seconds=_env_int("AURAL_SEND_DELAY_MIN_SECONDS", 20),
            linkedin_send_delay_max_seconds=max(
                _env_int("AURAL_SEND_DELAY_MIN_SECONDS", 20),
                _env_int("AURAL_SEND_DELAY_MAX_SECONDS", 40),
            ),
            linkedin_max_sends_per_day=_env_int("AURAL_MAX_SENDS_PER_DAY", 25),
        )
        settings.ensure_directories()
        return settings


def get_settings(root_dir: Path | None = None) -> Settings:
    return Settings.from_env(root_dir=root_dir)
