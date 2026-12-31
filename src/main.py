"""CLI entrypoint for the LinkedIn B2B Prospecting Agent."""

from __future__ import annotations

import argparse
import logging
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


def run_init_sheet(sheets_client: SheetsClient) -> dict[str, Any]:
    """Initialize spreadsheet tabs, headers, validations, and formatting."""
    sheets_client.init_sheet()
    logger.info("Initialized Leads, Config, and Blacklist tabs successfully.")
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

    if not queries:
        logger.warning("No enabled QUERY rows found in Config tab.")
        return {
            "mode": "discover",
            "target_limit": target_limit,
            "discovered": 0,
            "saved": 0,
            "skipped_blacklist": 0,
            "failed": 0,
        }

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

    stats = {
        "mode": "discover",
        "target_limit": target_limit,
        "discovered": len(candidates),
        "saved": 0,
        "skipped_blacklist": 0,
        "failed": 0,
    }

    now_str = datetime.now(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M")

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
        except Exception:
            stats["failed"] += 1
            logger.exception("Failed processing candidate %s", li_url)

    logger.info("Discovery summary: %s", stats)
    return stats


def run_followup(
    sheets_client: SheetsClient,
    search_client: SearchClient,
    analyzer: ProspectAnalyzer,
    limit_override: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Draft personalized follow-up messages for rows with Status='Accepted'."""
    accepted = sheets_client.get_accepted_leads_for_followup()
    if limit_override is not None and limit_override > 0:
        accepted = accepted[:limit_override]

    stats = {
        "mode": "followup",
        "eligible": len(accepted),
        "updated": 0,
        "failed": 0,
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
        except Exception:
            stats["failed"] += 1
            logger.exception(
                "Failed drafting follow-up for row %d (%s)", row_number, full_name
            )

    logger.info("Follow-up summary: %s", stats)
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
        )
        return 1 if stats["updated"] == 0 and stats["failed"] > 0 else 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
