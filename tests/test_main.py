"""End-to-end mocked tests for CLI orchestration in src/main.py."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.config import Settings
from src.main import (
    _compute_run_status,
    _get_github_run_url,
    run_backfill_messages,
    run_discover,
    run_fix_urls,
    run_followup,
)
from src.schemas import FollowUpDraft, ProspectReport, SuggestedMessageDraft


def _make_report(name: str, url: str) -> ProspectReport:
    return ProspectReport(
        full_name=name,
        linkedin_url=url,
        role_and_company="Head of eCommerce @ BrandX",
        market="AU",
        segment="Client",
        priority="HIGH",
        wgt_quick_angle="Tối ưu nền tảng eCommerce.",
        profile_overview="[Verified] Head of eCommerce.",
        company_intelligence="[Verified] Shopify brand.",
        recent_activities="[Unknown] Chưa có tin mới.",
        networking_opportunities="System integration.",
        personal_relevance="Kinh nghiệm ngành.",
        wgt_business_relevance="Tiềm năng khách hàng.",
        priority_assessment="HIGH.",
        recommended_approach="Hỏi thăm tự nhiên.",
        suggested_linkedin_message="Hi Alex, saw BrandX's recent Shopify Plus expansion in Australia—always interesting to follow how DTC teams scale operations there. Would love to connect!",
        sources_and_verification=[url],
    )


def test_run_discover_isolates_errors_and_respects_blacklist() -> None:
    sheets = MagicMock()
    sheets.get_config.return_value = (
        5,
        [{"query": '"Head of eCommerce" Australia', "market": "AU"}],
    )
    sheets.get_blacklist.return_value = (set(), {"blocked.example.com"})
    sheets.get_existing_lead_ids.return_value = set()

    search = MagicMock()
    search.xray_search_prospects.return_value = [
        {"lead_id": "id1", "linkedin_url": "https://www.linkedin.com/in/lead-one"},
        {"lead_id": "id2", "linkedin_url": "https://www.linkedin.com/in/lead-two"},
        {"lead_id": "id3", "linkedin_url": "https://www.linkedin.com/in/lead-three"},
    ]
    search.enrich_candidate.side_effect = [
        None,  # skipped by company domain blacklist
        {"lead_id": "id2", "linkedin_url": "https://www.linkedin.com/in/lead-two"},
        {"lead_id": "id3", "linkedin_url": "https://www.linkedin.com/in/lead-three"},
    ]

    analyzer = MagicMock()
    analyzer.analyze_prospect.side_effect = [
        RuntimeError("Simulated Gemini failure"),
        _make_report("Lead Three", "https://www.linkedin.com/in/lead-three"),
    ]

    stats = run_discover(sheets, search, analyzer, limit_override=3, dry_run=False)
    assert stats["discovered"] == 3
    assert stats["skipped_blacklist"] == 1
    assert stats["failed"] == 1
    assert stats["saved"] == 1
    sheets.append_leads_batch.assert_called_once()
    assert len(sheets.append_leads_batch.call_args.args[0]) == 1
    sheets.append_run_log.assert_called_once()
    log_kwargs = sheets.append_run_log.call_args.kwargs
    assert log_kwargs["mode"] == "discover"
    assert log_kwargs["status"] == "PARTIAL"
    assert log_kwargs["processed"] == 3
    assert log_kwargs["succeeded"] == 1
    assert log_kwargs["failed"] == 1
    assert "RuntimeError: Simulated Gemini failure" in log_kwargs["error_summary"]


def test_run_discover_dry_run_does_not_write_sheet() -> None:
    sheets = MagicMock()
    sheets.get_config.return_value = (2, [{"query": "Shopify AU", "market": "AU"}])
    sheets.get_blacklist.return_value = (set(), set())
    sheets.get_existing_lead_ids.return_value = set()

    search = MagicMock()
    search.xray_search_prospects.return_value = [
        {"lead_id": "id1", "linkedin_url": "https://www.linkedin.com/in/lead-one"}
    ]
    search.enrich_candidate.return_value = {
        "lead_id": "id1",
        "linkedin_url": "https://www.linkedin.com/in/lead-one",
    }

    analyzer = MagicMock()
    analyzer.analyze_prospect.return_value = _make_report(
        "Lead One", "https://www.linkedin.com/in/lead-one"
    )

    stats = run_discover(sheets, search, analyzer, dry_run=True)
    assert stats["saved"] == 1
    sheets.append_lead.assert_not_called()
    sheets.append_leads_batch.assert_not_called()
    sheets.append_run_log.assert_not_called()


def test_run_followup_updates_rows_and_isolates_errors() -> None:
    sheets = MagicMock()
    sheets.get_accepted_leads_for_followup.return_value = [
        {
            "row_number": 2,
            "Full Name": "Alex Chen",
            "Role & Company": "Head of eCommerce @ BrandX",
            "LinkedIn URL": "https://www.linkedin.com/in/alex-chen",
        },
        {
            "row_number": 3,
            "Full Name": "Maya Patel",
            "Role & Company": "Founder @ ShopCo",
            "LinkedIn URL": "https://www.linkedin.com/in/maya-patel",
        },
    ]

    search = MagicMock()
    search.fetch_post_accept_activity.return_value = {"snippets": [], "source_urls": []}

    analyzer = MagicMock()
    analyzer.draft_followup.side_effect = [
        RuntimeError("Transient failure"),
        FollowUpDraft(
            latest_activity_summary="[Verified] Expansion announcement.",
            suggested_message="Hi Maya, thanks for connecting!",
        ),
    ]

    stats = run_followup(sheets, search, analyzer, dry_run=False)
    assert stats["eligible"] == 2
    assert stats["failed"] == 1
    assert stats["updated"] == 1
    sheets.update_followup_row.assert_called_once()
    assert sheets.update_followup_row.call_args.kwargs["row_number"] == 3
    sheets.append_run_log.assert_called_once()
    log_kwargs = sheets.append_run_log.call_args.kwargs
    assert log_kwargs["mode"] == "followup"
    assert log_kwargs["status"] == "PARTIAL"
    assert "row 2 RuntimeError: Transient failure" in log_kwargs["error_summary"]


def test_run_log_helpers(monkeypatch) -> None:
    assert _compute_run_status(0, 0, 0) == "NO_WORK"
    assert _compute_run_status(3, 3, 0) == "SUCCESS"
    assert _compute_run_status(3, 1, 2) == "PARTIAL"
    assert _compute_run_status(3, 0, 3) == "FAILED"

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    assert _get_github_run_url() == "local"

    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    assert _get_github_run_url() == "https://github.com/owner/repo/actions/runs/42"


def test_run_discover_parallel_enrich_and_chunked_batch_flush() -> None:
    sheets = MagicMock()
    sheets.get_config.return_value = (
        5,
        [{"query": "Shopify AU", "market": "AU"}],
    )
    sheets.get_blacklist.return_value = (set(), set())
    sheets.get_existing_lead_ids.return_value = set()

    candidates = [
        {"lead_id": f"id{i}", "linkedin_url": f"https://www.linkedin.com/in/lead-{i}"}
        for i in range(1, 6)
    ]
    search = MagicMock()
    search.xray_search_prospects.return_value = candidates
    search.enrich_candidate.side_effect = lambda candidate, blacklisted_domains: candidate

    analyzer = MagicMock()
    analyzer.analyze_prospect.side_effect = lambda enriched: _make_report(
        f"Lead {enriched['lead_id']}", enriched["linkedin_url"]
    )

    stats = run_discover(
        sheets,
        search,
        analyzer,
        limit_override=5,
        dry_run=False,
        enrich_workers=3,
        batch_size=2,
    )

    assert stats["discovered"] == 5
    assert stats["saved"] == 5
    assert stats["failed"] == 0
    # 5 rows with batch_size=2 -> 3 batch flushes (2, 2, 1)
    assert sheets.append_leads_batch.call_count == 3
    flush_sizes = [len(c.args[0]) for c in sheets.append_leads_batch.call_args_list]
    assert flush_sizes == [2, 2, 1]


def test_settings_resolve_search_provider() -> None:
    both = Settings(
        gemini_api_key="g",
        tavily_api_key="tvly-1",
        serper_api_key="serp-1",
        google_sa_json="{}",
        sheet_id="s1",
    )
    assert both.resolve_search_provider("discover") == "tavily"

    serper_only = Settings(
        gemini_api_key="g",
        serper_api_key="serp-1",
        google_sa_json="{}",
        sheet_id="s1",
    )
    assert serper_only.resolve_search_provider("discover") == "serper"
    serper_only.require_for_mode("discover")

    tavily_only = Settings(
        gemini_api_key="g",
        tavily_api_key="tvly-1",
        google_sa_json="{}",
        sheet_id="s1",
    )
    assert tavily_only.resolve_search_provider("discover") == "tavily"
    tavily_only.require_for_mode("discover")

    neither = Settings(
        gemini_api_key="g",
        google_sa_json="{}",
        sheet_id="s1",
    )
    with pytest.raises(ValueError, match="TAVILY_API_KEY"):
        neither.require_for_mode("discover")

    forced_serper = Settings(
        gemini_api_key="g",
        tavily_api_key="tvly-1",
        search_provider="serper",
        google_sa_json="{}",
        sheet_id="s1",
    )
    with pytest.raises(ValueError, match="SERPER_API_KEY"):
        forced_serper.require_for_mode("discover")


def test_run_backfill_messages_updates_missing_rows_and_isolates_errors() -> None:
    sheets = MagicMock()
    sheets.get_leads_missing_suggested_message.return_value = [
        {
            "row_number": 2,
            "Full Name": "Alex Chen",
            "8. Recommended Approach": "Hỏi thăm tự nhiên về tăng trưởng DTC.",
        },
        {
            "row_number": 3,
            "Full Name": "Maya Patel",
            "8. Recommended Approach": "Hỏi thăm về mở rộng Shopify Plus.",
        },
    ]

    analyzer = MagicMock()
    analyzer.discover_model = "gemini-3.5-flash-lite"
    analyzer.draft_suggested_message.side_effect = [
        RuntimeError("Simulated Gemini failure"),
        SuggestedMessageDraft(
            suggested_linkedin_message="Hi Maya, noticed ShopCo scaling on Shopify Plus. Would love to connect!"
        ),
    ]

    stats = run_backfill_messages(sheets, analyzer, dry_run=False)
    assert stats["eligible"] == 2
    assert stats["failed"] == 1
    assert stats["updated"] == 1
    sheets.update_suggested_message_cell.assert_called_once_with(
        row_number=3,
        message="Hi Maya, noticed ShopCo scaling on Shopify Plus. Would love to connect!",
    )
    sheets.append_run_log.assert_called_once()
    log_kwargs = sheets.append_run_log.call_args.kwargs
    assert log_kwargs["mode"] == "backfill-messages"
    assert log_kwargs["status"] == "PARTIAL"
    assert log_kwargs["provider_and_model"] == "none / gemini-3.5-flash-lite"
    assert "row 2 RuntimeError: Simulated Gemini failure" in log_kwargs["error_summary"]


def test_settings_require_for_mode_backfill_messages() -> None:
    no_search_key = Settings(
        gemini_api_key="g",
        google_sa_json="{}",
        sheet_id="s1",
    )
    # No TAVILY_API_KEY or SERPER_API_KEY needed for backfill-messages
    no_search_key.require_for_mode("backfill-messages")

    missing_gemini = Settings(
        google_sa_json="{}",
        sheet_id="s1",
    )
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        missing_gemini.require_for_mode("backfill-messages")


def test_run_fix_urls_and_settings_requirement() -> None:
    minimal_settings = Settings(
        google_sa_json="{}",
        sheet_id="s1",
    )
    # Neither GEMINI_API_KEY nor search API key is required for fix-urls
    minimal_settings.require_for_mode("fix-urls")

    sheets = MagicMock()
    sheets.fix_linkedin_urls.return_value = {
        "scanned": 10,
        "fixed_rows": 2,
        "updated_cells": 4,
        "invalid_urls": 1,
    }

    result = run_fix_urls(sheets, dry_run=False)
    assert result == {
        "mode": "fix-urls",
        "scanned": 10,
        "fixed_rows": 2,
        "updated_cells": 4,
        "invalid_urls": 1,
    }
    sheets.fix_linkedin_urls.assert_called_once_with(dry_run=False)
    sheets.append_run_log.assert_called_once()
    log_kwargs = sheets.append_run_log.call_args.kwargs
    assert log_kwargs["mode"] == "fix-urls"
    assert log_kwargs["status"] == "SUCCESS"
    assert log_kwargs["provider_and_model"] == "none / none"
    assert log_kwargs["processed"] == 10
    assert log_kwargs["succeeded"] == 2
    assert log_kwargs["failed"] == 1
    assert log_kwargs["error_summary"] == "1 invalid LinkedIn URL(s)"

    # Dry run does not write to Logs tab
    sheets.reset_mock()
    run_fix_urls(sheets, dry_run=True)
    sheets.fix_linkedin_urls.assert_called_once_with(dry_run=True)
    sheets.append_run_log.assert_not_called()
