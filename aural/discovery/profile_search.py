"""Public web search integrations for LinkedIn profile discovery."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests
from bs4 import BeautifulSoup

from aural.discovery.url_validator import normalize_linkedin_url
from config.settings import Settings

logger = logging.getLogger("aural.discovery.profile_search")

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class SearchBlockedError(RuntimeError):
    """Raised when a search provider presents an anti-bot or CAPTCHA challenge."""


class SearchProviderError(RuntimeError):
    """Raised when a search provider request fails."""


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    source_provider: str
    rank: int


class ProfileSearcher:
    """Searches publicly indexed web results for LinkedIn personal profiles."""

    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self.provider = self._resolve_provider()

    def _resolve_provider(self) -> str:
        requested = self.settings.search_provider
        if requested != "auto":
            return requested
        if self.settings.serper_api_key:
            return "serper"
        if self.settings.google_cse_api_key and self.settings.google_cse_cx:
            return "google_cse"
        if self.settings.bing_search_api_key:
            return "bing"
        return "duckduckgo"

    @staticmethod
    def build_queries(
        name: str,
        company: str = "",
        job_title: str = "",
        additional_context: str = "",
    ) -> list[str]:
        parts = ['site:linkedin.com/in/', f'"{name.strip()}"']
        if company.strip():
            parts.append(f'"{company.strip()}"')
        if job_title.strip():
            parts.append(f'"{job_title.strip()}"')
        elif additional_context.strip():
            # Keep context concise in search query
            ctx_words = additional_context.strip().split()[:4]
            if ctx_words:
                parts.append(" ".join(ctx_words))

        queries = [" ".join(parts)]
        if company.strip() and job_title.strip():
            queries.append(f'site:linkedin.com/in/ "{name.strip()}" "{company.strip()}"')
        if company.strip() or job_title.strip():
            queries.append(f'site:linkedin.com/in/ "{name.strip()}"')
        return queries

    def search_person(
        self,
        name: str,
        company: str = "",
        job_title: str = "",
        additional_context: str = "",
    ) -> tuple[str, list[SearchResult]]:
        """Run search queries and return (primary_query_used, deduplicated_results)."""
        queries = self.build_queries(name, company, job_title, additional_context)
        seen_urls: set[str] = set()
        collected: list[SearchResult] = []
        primary_query = queries[0]

        for query in queries:
            raw_results = self._execute_with_retry(query)
            for item in raw_results:
                normalized = normalize_linkedin_url(item.url)
                if not normalized or normalized in seen_urls:
                    continue
                seen_urls.add(normalized)
                collected.append(
                    SearchResult(
                        title=item.title,
                        url=normalized,
                        snippet=item.snippet,
                        source_provider=item.source_provider,
                        rank=len(collected) + 1,
                    )
                )
                if len(collected) >= self.settings.search_max_results:
                    return query, collected
            if collected:
                return query, collected

        return primary_query, collected

    def _execute_with_retry(self, query: str, max_retries: int = 3) -> list[SearchResult]:
        last_error: Exception | None = None
        for attempt in range(1, max_retries + 1):
            try:
                return self._dispatch(query)
            except SearchBlockedError:
                raise
            except requests.RequestException as exc:
                last_error = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status is not None and status not in RETRYABLE_STATUS_CODES:
                    raise SearchProviderError(f"Search HTTP {status}: {exc}") from exc
                wait = min(2 ** (attempt - 1), 8)
                logger.warning(
                    "Search failed (attempt %d/%d, provider=%s): %s. Retrying in %ds.",
                    attempt,
                    max_retries,
                    self.provider,
                    exc,
                    wait,
                )
                time.sleep(wait)
        raise SearchProviderError(f"Search failed after {max_retries} attempts: {last_error}")

    def _dispatch(self, query: str) -> list[SearchResult]:
        if self.provider == "serper":
            return self._search_serper(query)
        if self.provider == "google_cse":
            return self._search_google_cse(query)
        if self.provider == "bing":
            return self._search_bing(query)
        if self.provider == "duckduckgo":
            return self._search_duckduckgo(query)
        raise SearchProviderError(f"Unsupported search provider: {self.provider}")

    def _search_serper(self, query: str) -> list[SearchResult]:
        if not self.settings.serper_api_key:
            raise SearchProviderError("SERPER_API_KEY is not configured.")
        resp = self.session.post(
            "https://google.serper.dev/search",
            headers={
                "X-API-KEY": self.settings.serper_api_key,
                "Content-Type": "application/json",
            },
            json={"q": query, "num": self.settings.search_max_results},
            timeout=self.settings.search_timeout_seconds,
        )
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("link", ""),
                snippet=item.get("snippet", ""),
                source_provider="serper",
                rank=idx + 1,
            )
            for idx, item in enumerate(data.get("organic", []))
        ]

    def _search_google_cse(self, query: str) -> list[SearchResult]:
        if not self.settings.google_cse_api_key or not self.settings.google_cse_cx:
            raise SearchProviderError("GOOGLE_CSE_API_KEY and GOOGLE_CSE_CX are required.")
        resp = self.session.get(
            "https://www.googleapis.com/customsearch/v1",
            params={
                "key": self.settings.google_cse_api_key,
                "cx": self.settings.google_cse_cx,
                "q": query,
                "num": min(self.settings.search_max_results, 10),
            },
            timeout=self.settings.search_timeout_seconds,
        )
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("link", ""),
                snippet=item.get("snippet", ""),
                source_provider="google_cse",
                rank=idx + 1,
            )
            for idx, item in enumerate(data.get("items", []))
        ]

    def _search_bing(self, query: str) -> list[SearchResult]:
        if not self.settings.bing_search_api_key:
            raise SearchProviderError("BING_SEARCH_API_KEY is not configured.")
        resp = self.session.get(
            "https://api.bing.microsoft.com/v7.0/search",
            headers={"Ocp-Apim-Subscription-Key": self.settings.bing_search_api_key},
            params={"q": query, "count": self.settings.search_max_results},
            timeout=self.settings.search_timeout_seconds,
        )
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        pages = data.get("webPages", {}).get("value", [])
        return [
            SearchResult(
                title=item.get("name", ""),
                url=item.get("url", ""),
                snippet=item.get("snippet", ""),
                source_provider="bing",
                rank=idx + 1,
            )
            for idx, item in enumerate(pages)
        ]

    def _search_duckduckgo(self, query: str) -> list[SearchResult]:
        resp = self.session.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
            },
            timeout=self.settings.search_timeout_seconds,
        )
        resp.raise_for_status()
        html = resp.text
        lowered = html.lower()
        if "anomaly-modal" in lowered or "bots use duckduckgo" in lowered:
            raise SearchBlockedError(
                "DuckDuckGo presented an anti-bot challenge; configure SERPER_API_KEY, "
                "GOOGLE_CSE_API_KEY, or BING_SEARCH_API_KEY for reliable API search."
            )

        soup = BeautifulSoup(html, "html.parser")
        results: list[SearchResult] = []
        for idx, node in enumerate(soup.select(".result")):
            link = node.select_one("a.result__a")
            if not link:
                continue
            href = self._decode_ddg_href(link.get("href", ""))
            title = link.get_text(" ", strip=True)
            snippet_node = node.select_one(".result__snippet")
            snippet = snippet_node.get_text(" ", strip=True) if snippet_node else ""
            if href:
                results.append(
                    SearchResult(
                        title=title,
                        url=href,
                        snippet=snippet,
                        source_provider="duckduckgo",
                        rank=idx + 1,
                    )
                )
        return results

    @staticmethod
    def _decode_ddg_href(href: str) -> str:
        if "uddg=" in href:
            parsed = urlparse(href)
            qs = parse_qs(parsed.query)
            if "uddg" in qs and qs["uddg"]:
                return unquote(qs["uddg"][0])
        if href.startswith("//"):
            return "https:" + href
        return href
