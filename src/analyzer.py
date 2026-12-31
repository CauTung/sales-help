"""Gemini API analyzer using google-genai structured outputs and retry logic."""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Callable, TypeVar

from google import genai
from google.genai import types

from src.prompts import (
    BACKFILL_MESSAGE_SYSTEM_PROMPT,
    DISCOVER_SYSTEM_PROMPT,
    FOLLOWUP_SYSTEM_PROMPT,
    build_backfill_message_user_prompt,
    build_discover_user_prompt,
    build_followup_user_prompt,
)
from src.schemas import FollowUpDraft, ProspectReport, SuggestedMessageDraft
from src.search import normalize_linkedin_url

logger = logging.getLogger(__name__)

T = TypeVar("T")

RETRYABLE_MARKERS = (
    "429",
    "resource_exhausted",
    "rate limit",
    "quota",
    "500",
    "502",
    "503",
    "504",
    "unavailable",
    "internal",
    "deadline",
    "timeout",
    "connection",
)


def _is_retryable_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code in {429, 500, 502, 503, 504}:
        return True
    status_code = getattr(exc, "status_code", None)
    if status_code in {429, 500, 502, 503, 504}:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in RETRYABLE_MARKERS)


class ProspectAnalyzer:
    """Wrapper around google-genai for ProspectReport and FollowUpDraft generation."""

    def __init__(
        self,
        api_key: str,
        discover_model: str = "gemini-3.5-flash-lite",
        followup_model: str = "gemini-3.6-flash",
        request_delay_sec: float = 1.0,
        max_retries: int = 5,
        client: Any = None,
    ) -> None:
        self.discover_model = discover_model
        self.followup_model = followup_model
        self.request_delay_sec = max(0.0, request_delay_sec)
        self.max_retries = max(1, max_retries)
        self.client = client if client is not None else genai.Client(api_key=api_key)
        self._last_call_ts: float = 0.0

    def _pace_request(self) -> None:
        if self.request_delay_sec <= 0 or self._last_call_ts == 0.0:
            return
        elapsed = time.monotonic() - self._last_call_ts
        remaining = self.request_delay_sec - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _call_with_retry(self, fn: Callable[[], T]) -> T:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            self._pace_request()
            try:
                result = fn()
                self._last_call_ts = time.monotonic()
                return result
            except Exception as exc:
                self._last_call_ts = time.monotonic()
                last_exc = exc
                if attempt >= self.max_retries - 1 or not _is_retryable_error(exc):
                    raise
                backoff = min(2 ** (attempt + 1), 32)
                jitter = random.uniform(0.0, 0.5)
                sleep_for = backoff + jitter
                logger.warning(
                    "Gemini API transient error (attempt %d/%d): %s. Retrying in %.2fs",
                    attempt + 1,
                    self.max_retries,
                    exc,
                    sleep_for,
                )
                time.sleep(sleep_for)
        assert last_exc is not None
        raise last_exc

    def analyze_prospect(self, candidate_bundle: dict[str, Any]) -> ProspectReport:
        """Analyze an enriched prospect bundle and return a validated ProspectReport."""
        user_prompt = build_discover_user_prompt(candidate_bundle)
        config = types.GenerateContentConfig(
            system_instruction=DISCOVER_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=ProspectReport,
        )

        def _invoke() -> Any:
            return self.client.models.generate_content(
                model=self.discover_model,
                contents=user_prompt,
                config=config,
            )

        response = self._call_with_retry(_invoke)
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, ProspectReport):
            report = parsed
        elif isinstance(parsed, dict):
            report = ProspectReport.model_validate(parsed)
        else:
            raw_text = getattr(response, "text", "") or ""
            report = ProspectReport.model_validate_json(raw_text)

        # Ensure canonical LinkedIn URL is preserved
        canonical_url = normalize_linkedin_url(
            str(candidate_bundle.get("linkedin_url", ""))
        ) or normalize_linkedin_url(report.linkedin_url)
        if canonical_url:
            report.linkedin_url = canonical_url

        # Merge verified source URLs so nothing gathered during research is dropped
        verified_sources: list[str] = []
        for url in list(report.sources_and_verification) + list(
            candidate_bundle.get("source_urls") or []
        ):
            cleaned = str(url).strip()
            if cleaned and cleaned not in verified_sources:
                verified_sources.append(cleaned)
        report.sources_and_verification = verified_sources

        return report

    def draft_followup(
        self,
        lead_row: dict[str, Any],
        post_accept_context: dict[str, Any],
    ) -> FollowUpDraft:
        """Generate a personalized post-accept LinkedIn follow-up message."""
        user_prompt = build_followup_user_prompt(lead_row, post_accept_context)
        config = types.GenerateContentConfig(
            system_instruction=FOLLOWUP_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=FollowUpDraft,
        )

        def _invoke() -> Any:
            return self.client.models.generate_content(
                model=self.followup_model,
                contents=user_prompt,
                config=config,
            )

        response = self._call_with_retry(_invoke)
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, FollowUpDraft):
            return parsed
        if isinstance(parsed, dict):
            return FollowUpDraft.model_validate(parsed)
        raw_text = getattr(response, "text", "") or ""
        return FollowUpDraft.model_validate_json(raw_text)

    def draft_suggested_message(
        self,
        lead_row: dict[str, Any],
    ) -> SuggestedMessageDraft:
        """Generate Column T suggested LinkedIn message based on Column S for an existing row."""
        user_prompt = build_backfill_message_user_prompt(lead_row)
        config = types.GenerateContentConfig(
            system_instruction=BACKFILL_MESSAGE_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=SuggestedMessageDraft,
        )

        def _invoke() -> Any:
            return self.client.models.generate_content(
                model=self.discover_model,
                contents=user_prompt,
                config=config,
            )

        response = self._call_with_retry(_invoke)
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, SuggestedMessageDraft):
            return parsed
        if isinstance(parsed, dict):
            return SuggestedMessageDraft.model_validate(parsed)
        raw_text = getattr(response, "text", "") or ""
        return SuggestedMessageDraft.model_validate_json(raw_text)
