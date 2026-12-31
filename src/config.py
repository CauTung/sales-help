"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the prospecting agent."""

    gemini_api_key: str = ""
    tavily_api_key: str = ""
    serper_api_key: str = ""
    search_provider: str = "auto"
    google_sa_json: str = ""
    sheet_id: str = ""
    gemini_model_discover: str = "gemini-3.5-flash-lite"
    gemini_model_followup: str = "gemini-3.6-flash"
    gemini_request_delay_sec: float = 0.5
    enrich_workers: int = 4
    sheets_batch_size: int = 10
    tavily_compact_enrich: bool = True
    jina_api_key: str = ""
    jina_max_chars: int = 3500
    timezone: str = "Asia/Ho_Chi_Minh"

    @classmethod
    def from_env(cls, load_dotenv_file: bool = True) -> "Settings":
        """Load settings from process environment (and optional .env file)."""
        if load_dotenv_file:
            load_dotenv(override=False)

        raw_delay = os.getenv("GEMINI_REQUEST_DELAY_SEC", "0.5").strip()
        raw_max_chars = os.getenv("JINA_MAX_CHARS", "3500").strip()
        raw_workers = os.getenv("ENRICH_WORKERS", "4").strip()
        raw_batch_size = os.getenv("SHEETS_BATCH_SIZE", "10").strip()
        raw_compact = os.getenv("TAVILY_COMPACT_ENRICH", "true").strip().lower()

        workers = int(raw_workers) if raw_workers else 4
        workers = max(1, min(workers, 8))
        batch_size = int(raw_batch_size) if raw_batch_size else 10
        batch_size = max(1, min(batch_size, 50))

        return cls(
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            tavily_api_key=os.getenv("TAVILY_API_KEY", "").strip(),
            serper_api_key=os.getenv("SERPER_API_KEY", "").strip(),
            search_provider=os.getenv("SEARCH_PROVIDER", "auto").strip().lower()
            or "auto",
            google_sa_json=os.getenv("GOOGLE_SA_JSON", "").strip(),
            sheet_id=os.getenv("SHEET_ID", "").strip(),
            gemini_model_discover=os.getenv(
                "GEMINI_MODEL_DISCOVER", "gemini-3.5-flash-lite"
            ).strip()
            or "gemini-3.5-flash-lite",
            gemini_model_followup=os.getenv(
                "GEMINI_MODEL_FOLLOWUP", "gemini-3.6-flash"
            ).strip()
            or "gemini-3.6-flash",
            gemini_request_delay_sec=float(raw_delay) if raw_delay else 0.5,
            enrich_workers=workers,
            sheets_batch_size=batch_size,
            tavily_compact_enrich=raw_compact not in {"false", "0", "no", "off"},
            jina_api_key=os.getenv("JINA_API_KEY", "").strip(),
            jina_max_chars=int(raw_max_chars) if raw_max_chars else 3500,
            timezone=os.getenv("TIMEZONE", "Asia/Ho_Chi_Minh").strip()
            or "Asia/Ho_Chi_Minh",
        )

    def resolve_search_provider(self, mode: str = "") -> str:
        """Resolve active search provider ('tavily' or 'serper') and validate its key."""
        provider = (self.search_provider or "auto").strip().lower()
        mode_suffix = f" for mode '{mode}'" if mode else ""

        if provider == "tavily":
            if not self.tavily_api_key:
                raise ValueError(
                    f"Missing TAVILY_API_KEY{mode_suffix} (SEARCH_PROVIDER=tavily)."
                )
            return "tavily"

        if provider == "serper":
            if not self.serper_api_key:
                raise ValueError(
                    f"Missing SERPER_API_KEY{mode_suffix} (SEARCH_PROVIDER=serper)."
                )
            return "serper"

        if provider == "auto":
            if self.tavily_api_key:
                return "tavily"
            if self.serper_api_key:
                return "serper"
            raise ValueError(
                f"Missing search API key{mode_suffix}: set TAVILY_API_KEY (recommended) or SERPER_API_KEY."
            )

        raise ValueError(
            f"Unsupported SEARCH_PROVIDER '{self.search_provider}'. Expected: auto, tavily, or serper."
        )

    def require_for_mode(self, mode: str, dry_run: bool = False) -> None:
        """Validate required environment variables for the selected CLI mode."""
        required: list[tuple[str, str]] = [
            ("GOOGLE_SA_JSON", self.google_sa_json),
            ("SHEET_ID", self.sheet_id),
        ]

        if mode in {"discover", "followup", "backfill-messages"}:
            required.append(("GEMINI_API_KEY", self.gemini_api_key))
            if dry_run:
                # Dry-run still needs API keys to fetch/analyze unless sheets aren't used,
                # so keep the full check; only skip write operations.
                pass
        elif mode not in {"init-sheet", "sync-config", "fix-urls"}:
            raise ValueError(f"Unsupported mode: {mode}")

        missing = [name for name, value in required if not value]
        if missing:
            raise ValueError(
                f"Missing required environment variable(s) for mode '{mode}': "
                + ", ".join(missing)
            )

        if mode in {"discover", "followup"}:
            self.resolve_search_provider(mode=mode)
