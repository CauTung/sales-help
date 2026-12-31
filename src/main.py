"""CLI entrypoint for the LinkedIn B2B Prospecting Agent."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

# Ensure both `python src/main.py` and `python -m src.main` work cleanly.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.analyzer import ProspectAnalyzer
from src.config import Settings
from src.search import SearchClient
from src.sheets import SheetsClient

logger = logging.getLogger("prospect_agent")


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def _get_github_run_url() -> str:
    """Return the clickable GitHub Actions run URL when running in CI, else 'local'."""
    server = os.getenv("GITHUB_SERVER_URL", "").strip().rstrip("/")
    repo = os.getenv("GITHUB_REPOSITORY", "").strip().strip("/")
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return "local"


def _get_trigger_source() -> str:
    """Return GitHub event name when running in CI, else 'local'."""
    return os.getenv("GITHUB_EVENT_NAME", "").strip() or "local"


def _compute_run_status(total: int, succeeded: int, failed: int) -> str:
    """Compute concise run status for the Logs tab."""
    if failed > 0 and succeeded == 0:
        return "FAILED"
    if failed > 0 and succeeded > 0:
        return "PARTIAL"
    if total == 0:
        return "NO_WORK"
    return "SUCCESS"


def _format_error_summary(
    errors: list[str], max_items: int = 3, max_chars: int = 500
) -> str:
    """Deduplicate and truncate error messages into a single readable summary string."""
    unique: list[str] = []
    for err in errors:
        cleaned = str(err).strip()
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    if not unique:
        return ""
    shown = unique[:max_items]
    summary = " | ".join(shown)
    extra = len(unique) - len(shown)
    if extra > 0:
        summary += f" (+{extra} more)"
    if len(summary) > max_chars:
        return summary[: max_chars - 3] + "..."
    return summary


def _safe_append_run_log(
    sheets_client: SheetsClient,
    *,
    timestamp: str,
    mode: str,
    status: str,
    trigger: str,
    provider_and_model: str,
    processed: int,
    succeeded: int,
    failed: int,
    error_summary: str = "",
    run_url: str = "",
) -> None:
    """Best-effort write to the Logs tab so logging failures never mask the main result."""
    try:
        sheets_client.append_run_log(
            timestamp=timestamp,
            mode=mode,
            status=status,
            trigger=trigger,
            provider_and_model=provider_and_model,
            processed=processed,
            succeeded=succeeded,
            failed=failed,
            error_summary=error_summary,
            run_url=run_url,
        )
    except Exception:
        logger.exception("Failed writing execution log row to Logs tab.")


def run_init_sheet(sheets_client: SheetsClient) -> dict[str, Any]:
    """Initialize spreadsheet tabs, headers, validations, and formatting."""
    sheets_client.init_sheet()
    logger.info("Initialized Leads, Config, Blacklist, and Logs tabs successfully.")
    return {"mode": "init-sheet", "status": "ok"}


def run_discover(
    sheets_client: SheetsClient,
    search_client: SearchClient,
    analyzer: ProspectAnalyzer,
    limit_override: int | None = None,
    dry_run: bool = False,
    timezone: str = "Asia/Ho_Chi_Minh",
) -> dict[str, Any]:
    """Discover new LinkedIn prospects, analyze them, and append rows to Leads."""
    daily_limit, queries = sheets_client.get_config()
    target_limit = limit_override if limit_override is not None else daily_limit
    provider_and_model = (
        f"{getattr(search_client, 'provider', 'unknown')} / "
        f"{getattr(analyzer, 'discover_model', 'unknown')}"
    )
    now_dt = datetime.now(ZoneInfo(timezone))
    now_str = now_dt.strftime("%Y-%m-%d %H:%M")
    log_ts = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    if not queries:
        logger.warning("No enabled QUERY rows found in Config tab.")
        stats = {
            "mode": "discover",
            "target_limit": target_limit,
            "discovered": 0,
            "saved": 0,
            "skipped_blacklist": 0,
            "failed": 0,
            "errors": [],
        }
        if not dry_run:
            _safe_append_run_log(
                sheets_client,
                timestamp=log_ts,
                mode="discover",
                status="NO_WORK",
                trigger=_get_trigger_source(),
                provider_and_model=provider_and_model,
                processed=0,
                succeeded=0,
                failed=0,
                error_summary="No enabled QUERY rows in Config",
                run_url=_get_github_run_url(),
            )
        return stats

    blacklisted_urls, blacklisted_domains = sheets_client.get_blacklist()
    existing_lead_ids = sheets_client.get_existing_lead_ids()

    logger.info(
        "Starting discovery: target=%d, queries=%d, existing=%d, blacklisted_urls=%d, blacklisted_domains=%d",
        target_limit,
        len(queries),
        len(existing_lead_ids),
        len(blacklisted_urls),
        len(blacklisted_domains),
    )

    candidates = search_client.xray_search_prospects(
        queries=queries,
        existing_lead_ids=existing_lead_ids,
        blacklisted_urls=blacklisted_urls,
        limit=target_limit,
    )

    errors: list[str] = []
    stats: dict[str, Any] = {
        "mode": "discover",
        "target_limit": target_limit,
        "discovered": len(candidates),
        "saved": 0,
        "skipped_blacklist": 0,
        "failed": 0,
        "errors": errors,
    }

    for idx, candidate in enumerate(candidates, start=1):
        li_url = candidate.get("linkedin_url", "")
        lead_id = candidate.get("lead_id", "")
        try:
            logger.info("[%d/%d] Enriching %s", idx, len(candidates), li_url)
            enriched = search_client.enrich_candidate(
                candidate=candidate,
                blacklisted_domains=blacklisted_domains,
            )
            if enriched is None:
                stats["skipped_blacklist"] += 1
                continue

            report = analyzer.analyze_prospect(enriched)
            if dry_run:
                logger.info(
                    "[DRY-RUN] %s | %s | %s | %s | %s",
                    lead_id,
                    report.priority,
                    report.market,
                    report.full_name,
                    report.role_and_company,
                )
            else:
                sheets_client.append_lead(
                    lead_id=lead_id,
                    report=report,
                    created_at=now_str,
                )
            stats["saved"] += 1
        except Exception as exc:
            stats["failed"] += 1
            errors.append(f"{type(exc).__name__}: {str(exc)[:180]}")
            logger.exception("Failed processing candidate %s", li_url)

    logger.info("Discovery summary: %s", stats)
    if not dry_run:
        _safe_append_run_log(
            sheets_client,
            timestamp=datetime.now(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M:%S"),
            mode="discover",
            status=_compute_run_status(
                stats["discovered"], stats["saved"], stats["failed"]
            ),
            trigger=_get_trigger_source(),
            provider_and_model=provider_and_model,
            processed=stats["discovered"],
            succeeded=stats["saved"],
            failed=stats["failed"],
            error_summary=_format_error_summary(errors),
            run_url=_get_github_run_url(),
        )
    return stats


def run_followup(
    sheets_client: SheetsClient,
    search_client: SearchClient,
    analyzer: ProspectAnalyzer,
    limit_override: int | None = None,
    dry_run: bool = False,
    timezone: str = "Asia/Ho_Chi_Minh",
) -> dict[str, Any]:
    """Draft personalized follow-up messages for rows with Status='Accepted'."""
    accepted = sheets_client.get_accepted_leads_for_followup()
    if limit_override is not None and limit_override > 0:
        accepted = accepted[:limit_override]

    provider_and_model = (
        f"{getattr(search_client, 'provider', 'unknown')} / "
        f"{getattr(analyzer, 'followup_model', 'unknown')}"
    )
    errors: list[str] = []
    stats: dict[str, Any] = {
        "mode": "followup",
        "eligible": len(accepted),
        "updated": 0,
        "failed": 0,
        "errors": errors,
    }

    logger.info("Found %d accepted lead(s) pending follow-up draft.", len(accepted))

    for idx, lead_row in enumerate(accepted, start=1):
        row_number = int(lead_row["row_number"])
        full_name = str(lead_row.get("Full Name", "")).strip()
        role_and_company = str(lead_row.get("Role & Company", "")).strip()
        li_url = str(lead_row.get("LinkedIn URL", "")).strip()

        try:
            logger.info(
                "[%d/%d] Fetching post-accept activity for row %d (%s)",
                idx,
                len(accepted),
                row_number,
                full_name,
            )
            activity = search_client.fetch_post_accept_activity(
                full_name=full_name,
                role_and_company=role_and_company,
                linkedin_url=li_url,
            )
            draft = analyzer.draft_followup(
                lead_row=lead_row,
                post_accept_context=activity,
            )
            if dry_run:
                logger.info(
                    "[DRY-RUN] Row %d (%s) -> Ready to Message\nActivity: %s\nMessage:\n%s",
                    row_number,
                    full_name,
                    draft.latest_activity_summary,
                    draft.suggested_message,
                )
            else:
                sheets_client.update_followup_row(row_number=row_number, draft=draft)
            stats["updated"] += 1
        except Exception as exc:
            stats["failed"] += 1
            errors.append(f"row {row_number} {type(exc).__name__}: {str(exc)[:160]}")
            logger.exception(
                "Failed drafting follow-up for row %d (%s)", row_number, full_name
            )

    logger.info("Follow-up summary: %s", stats)
    if not dry_run:
        _safe_append_run_log(
            sheets_client,
            timestamp=datetime.now(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M:%S"),
            mode="followup",
            status=_compute_run_status(
                stats["eligible"], stats["updated"], stats["failed"]
            ),
            trigger=_get_trigger_source(),
            provider_and_model=provider_and_model,
            processed=stats["eligible"],
            succeeded=stats["updated"],
            failed=stats["failed"],
            error_summary=_format_error_summary(errors),
            run_url=_get_github_run_url(),
        )
    return stats


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="LinkedIn B2B Prospecting Agent backed by Google Sheets."
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=["discover", "followup", "init-sheet"],
        help="Execution mode: discover new leads, draft follow-ups, or initialize sheet tabs.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Override DAILY_LIMIT (discover) or max rows processed (followup).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run search and analysis without writing updates to Google Sheets.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI main entry point."""
    args = parse_args(argv)
    _configure_logging(verbose=args.verbose)

    if args.limit is not None and args.limit <= 0:
        logger.error("--limit must be a positive integer.")
        return 2

    settings = Settings.from_env()
    try:
        settings.require_for_mode(args.mode, dry_run=args.dry_run)
    except ValueError as exc:
        logger.error("%s", exc)
        return 2

    sheets_client = SheetsClient(
        sheet_id=settings.sheet_id,
        sa_json_or_path=settings.google_sa_json,
    )

    if args.mode == "init-sheet":
        run_init_sheet(sheets_client)
        return 0

    search_provider = settings.resolve_search_provider(mode=args.mode)
    logger.info("Using search provider: %s", search_provider)
    search_client = SearchClient(
        serper_api_key=settings.serper_api_key,
        tavily_api_key=settings.tavily_api_key,
        provider=search_provider,
        jina_api_key=settings.jina_api_key,
        jina_max_chars=settings.jina_max_chars,
    )
    analyzer = ProspectAnalyzer(
        api_key=settings.gemini_api_key,
        discover_model=settings.gemini_model_discover,
        followup_model=settings.gemini_model_followup,
        request_delay_sec=settings.gemini_request_delay_sec,
    )

    try:
        if args.mode == "discover":
            stats = run_discover(
                sheets_client=sheets_client,
                search_client=search_client,
                analyzer=analyzer,
                limit_override=args.limit,
                dry_run=args.dry_run,
                timezone=settings.timezone,
            )
            return 1 if stats["saved"] == 0 and stats["failed"] > 0 else 0

        if args.mode == "followup":
            stats = run_followup(
                sheets_client=sheets_client,
                search_client=search_client,
                analyzer=analyzer,
                limit_override=args.limit,
                dry_run=args.dry_run,
                timezone=settings.timezone,
            )
            return 1 if stats["updated"] == 0 and stats["failed"] > 0 else 0
    except Exception as exc:
        logger.exception("Fatal error during mode '%s'", args.mode)
        if not args.dry_run:
            active_model = (
                settings.gemini_model_discover
                if args.mode == "discover"
                else settings.gemini_model_followup
            )
            _safe_append_run_log(
                sheets_client,
                timestamp=datetime.now(ZoneInfo(settings.timezone)).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                mode=args.mode,
                status="FAILED",
                trigger=_get_trigger_source(),
                provider_and_model=f"{search_provider} / {active_model}",
                processed=0,
                succeeded=0,
                failed=1,
                error_summary=f"{type(exc).__name__}: {str(exc)[:450]}",
                run_url=_get_github_run_url(),
            )
        return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
