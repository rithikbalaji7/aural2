"""Configurable LLM client supporting OpenAI-compatible, Gemini, and Anthropic APIs."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import requests

from config.settings import Settings

logger = logging.getLogger("aural.ai.llm_client")

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class LLMConfigurationError(RuntimeError):
    """Raised when an LLM call is requested but no provider is configured."""


class LLMRequestError(RuntimeError):
    """Raised when an LLM API call fails after retries."""


class LLMClient:
    """Unified HTTP client for OpenAI, Gemini, and Anthropic chat/generation APIs."""

    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self.provider = self._resolve_provider()

    def _resolve_provider(self) -> str:
        requested = self.settings.llm_provider
        if requested != "auto":
            return requested
        if self.settings.openai_api_key:
            return "openai"
        if self.settings.gemini_api_key:
            return "gemini"
        if self.settings.anthropic_api_key:
            return "anthropic"
        return "none"

    @property
    def is_configured(self) -> bool:
        if self.provider == "openai":
            return bool(self.settings.openai_api_key)
        if self.provider == "gemini":
            return bool(self.settings.gemini_api_key)
        if self.provider == "anthropic":
            return bool(self.settings.anthropic_api_key)
        return False

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_retries: int = 3,
    ) -> str:
        if not self.is_configured:
            raise LLMConfigurationError(
                "No LLM API key configured. Set OPENAI_API_KEY, GEMINI_API_KEY, or ANTHROPIC_API_KEY."
            )

        last_error: Exception | None = None
        for attempt in range(1, max_retries + 1):
            try:
                if self.provider == "openai":
                    return self._call_openai(system_prompt, user_prompt, temperature, json_mode)
                if self.provider == "gemini":
                    return self._call_gemini(system_prompt, user_prompt, temperature, json_mode)
                if self.provider == "anthropic":
                    return self._call_anthropic(system_prompt, user_prompt, temperature)
                raise LLMConfigurationError(f"Unsupported LLM provider: {self.provider}")
            except requests.RequestException as exc:
                last_error = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status is not None and status not in RETRYABLE_STATUS_CODES:
                    raise LLMRequestError(f"LLM API returned HTTP {status}: {exc}") from exc
                wait = min(2 ** (attempt - 1), 8)
                logger.warning(
                    "LLM request failed (attempt %d/%d, provider=%s): %s. Retrying in %ds.",
                    attempt,
                    max_retries,
                    self.provider,
                    exc,
                    wait,
                )
                time.sleep(wait)

        raise LLMRequestError(f"LLM request failed after {max_retries} attempts: {last_error}")

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        raw = self.complete(system_prompt, user_prompt, temperature=temperature, json_mode=True)
        return self._parse_json(raw)

    def _call_openai(
        self, system_prompt: str, user_prompt: str, temperature: float, json_mode: bool
    ) -> str:
        url = f"{self.settings.openai_base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.openai_api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.settings.openai_model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        resp = self.session.post(
            url,
            headers=headers,
            json=payload,
            timeout=self.settings.llm_timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()

    def _call_gemini(
        self, system_prompt: str, user_prompt: str, temperature: float, json_mode: bool
    ) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.gemini_model}:generateContent"
        )
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.settings.gemini_api_key,
        }
        generation_config: dict[str, Any] = {"temperature": temperature}
        if json_mode:
            generation_config["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": generation_config,
        }
        resp = self.session.post(
            url,
            headers=headers,
            json=payload,
            timeout=self.settings.llm_timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            raise LLMRequestError(f"Gemini returned no candidates: {data}")
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(part.get("text", "") for part in parts).strip()

    def _call_anthropic(
        self, system_prompt: str, user_prompt: str, temperature: float
    ) -> str:
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": self.settings.anthropic_api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": self.settings.anthropic_model,
            "max_tokens": 1024,
            "temperature": temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        resp = self.session.post(
            url,
            headers=headers,
            json=payload,
            timeout=self.settings.llm_timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
        content = data.get("content", [])
        return "".join(
            block.get("text", "") for block in content if block.get("type") == "text"
        ).strip()

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        cleaned = raw.strip()
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
        if fence_match:
            cleaned = fence_match.group(1)
        else:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end != -1 and end > start:
                cleaned = cleaned[start : end + 1]
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise LLMRequestError(f"Failed to parse JSON from LLM response: {raw[:200]}") from exc
        if not isinstance(parsed, dict):
            raise LLMRequestError(f"Expected JSON object from LLM, got {type(parsed).__name__}")
        return parsed
