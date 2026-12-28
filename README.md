# Aural — Autonomous AI-Powered LinkedIn Prospect Discovery & Messaging

Aural automates LinkedIn prospect discovery, personalized message drafting, operation mapping, weekend scheduling, and human-approved LinkedIn messaging via Chrome CDP.

You only need to add people's names (and optional company, job title, and context) to `data/input_names.csv`. Aural handles profile discovery, confidence scoring, message generation, operation creation, and referential integrity across `data/people_results.csv`, `data/messages.csv`, `data/operations.csv`, and `data/aural.db`.

## Architecture

- `config/settings.py` — Environment-variable & `.env` configuration.
- `aural/db.py` — SQLite primary store (`data/aural.db`) with automatic CSV export/sync.
- `aural/discovery/` — Public web search (`serper`, `google_cse`, `bing`, `duckduckgo`), URL normalization/validation, and LLM + heuristic profile matching.
- `aural/ai/` — Configurable LLM client (`openai`, `gemini`, `anthropic`) and personalized message generator.
- `aural/contacts/people_manager.py` — Prospect deduplication, CSV import, and discovery history.
- `aural/messaging/` — Message lifecycle (`message_manager.py`) and LinkedIn CDP integration (`message_sender.py`, reusing `linkedin_send_messages.py`).
- `aural/operations/` — Operation deduplication (`operations_manager.py`) and URL-change propagation (`relationship_mapper.py`).
- `aural/scheduler/weekend_scheduler.py` — Persistent Saturday/Sunday automation with checkpoint recovery and reports in `logs/`.
- `main.py` — Interactive menu & CLI.
- `linkedin_send_messages.py` / `linkedin_test.py` — Preserved LinkedIn CDP Playwright scripts.

## Setup

1. Install dependencies:
   ```cmd
   py -m pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and configure your search and LLM keys:
   - Search: `SERPER_API_KEY` (recommended), `GOOGLE_CSE_API_KEY` + `GOOGLE_CSE_CX`, `BING_SEARCH_API_KEY`, or `AURAL_SEARCH_PROVIDER=duckduckgo` (no key, subject to rate limits).
   - LLM: `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `ANTHROPIC_API_KEY`.
3. Add prospects to `data/input_names.csv`:
   ```csv
   name,company,job_title,additional_context
   Ada Lovelace,Analytical Engines,Mathematician,Met at London tech summit
   ```

## Usage

Interactive menu:
```cmd
py main.py
```

CLI commands:
```cmd
py main.py run                  # Import input_names.csv, discover profiles, draft messages, create operations
py main.py people               # View discovered people
py main.py urls                 # View LinkedIn URLs and confidence scores
py main.py messages             # View generated messages
py main.py approve-message MSG-0001
py main.py execute --dry-run    # Preview approved operations
py main.py execute              # Send approved operations via Chrome CDP (port 9222)
py main.py weekend --force      # Run weekend automation immediately & generate report
py main.py weekend --daemon     # Run persistent weekend scheduler
```

## LinkedIn CDP Setup (for Sending)

1. Start Chrome with remote debugging enabled on port `9222` and sign in to LinkedIn manually:
   ```cmd
   "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="%LOCALAPPDATA%\Chrome-CDP-LinkedIn"
   ```
2. Leave that Chrome window open with a LinkedIn tab active, then run `py main.py execute`.
3. Aural stops immediately on any LinkedIn security/verification prompt or ambiguous UI control and never bypasses anti-bot protections.

## Running Tests

```cmd
py -m pytest tests/ -v
```
