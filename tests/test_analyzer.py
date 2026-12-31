"""Tests for Gemini ProspectAnalyzer structured parsing and retry logic."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.analyzer import ProspectAnalyzer
from src.schemas import FollowUpDraft, ProspectReport, SuggestedMessageDraft


def _sample_report_dict() -> dict:
    return {
        "full_name": "Alex Chen",
        "linkedin_url": "https://au.linkedin.com/in/alex-chen/?ref=1",
        "role_and_company": "Head of eCommerce @ BrandX",
        "market": "AU",
        "segment": "Client",
        "priority": "HIGH",
        "wgt_quick_angle": "BrandX vận hành trên Shopify tại Úc.",
        "profile_overview": "[Verified] Head of eCommerce tại BrandX.",
        "company_intelligence": "[Verified] Website https://brandx.example.com.",
        "recent_activities": "[Unknown] Chưa có tin tức mới.",
        "networking_opportunities": "Tích hợp hệ thống eCommerce.",
        "personal_relevance": "Kinh nghiệm scale DTC.",
        "wgt_business_relevance": "Khách hàng tiềm năng.",
        "priority_assessment": "Market AU + Role cao -> HIGH.",
        "recommended_approach": "Hỏi thăm tự nhiên về thị trường Úc.",
        "suggested_linkedin_message": "Hi Alex, saw BrandX's recent Shopify Plus expansion in Australia—always interesting to follow how DTC teams scale operations there. Would love to connect!",
        "sources_and_verification": ["https://brandx.example.com"],
    }


def test_analyze_prospect_uses_parsed_response_and_normalizes_url() -> None:
    report_obj = ProspectReport.model_validate(_sample_report_dict())
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(
        parsed=report_obj,
        text="",
    )

    analyzer = ProspectAnalyzer(
        api_key="test",
        request_delay_sec=0.0,
        client=mock_client,
    )
    result = analyzer.analyze_prospect(
        {
            "linkedin_url": "https://www.linkedin.com/in/alex-chen",
            "full_name": "Alex Chen",
            "source_urls": [
                "https://www.linkedin.com/in/alex-chen",
                "https://brandx.example.com",
            ],
        }
    )

    assert result.linkedin_url == "https://www.linkedin.com/in/alex-chen"
    assert "https://www.linkedin.com/in/alex-chen" in result.sources_and_verification
    assert "https://brandx.example.com" in result.sources_and_verification


def test_analyze_prospect_falls_back_to_json_text() -> None:
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(
        parsed=None,
        text=json.dumps(_sample_report_dict()),
    )

    analyzer = ProspectAnalyzer(
        api_key="test",
        request_delay_sec=0.0,
        client=mock_client,
    )
    result = analyzer.analyze_prospect(
        {"linkedin_url": "https://www.linkedin.com/in/alex-chen", "source_urls": []}
    )
    assert isinstance(result, ProspectReport)
    assert result.full_name == "Alex Chen"


def test_analyze_prospect_retries_on_429() -> None:
    class RateLimitError(Exception):
        code = 429

    report_obj = ProspectReport.model_validate(_sample_report_dict())
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = [
        RateLimitError("429 RESOURCE_EXHAUSTED"),
        RateLimitError("429 quota exceeded"),
        SimpleNamespace(parsed=report_obj, text=""),
    ]

    analyzer = ProspectAnalyzer(
        api_key="test",
        request_delay_sec=0.0,
        max_retries=4,
        client=mock_client,
    )
    with patch("src.analyzer.time.sleep") as mock_sleep:
        result = analyzer.analyze_prospect(
            {"linkedin_url": "https://www.linkedin.com/in/alex-chen", "source_urls": []}
        )

    assert result.priority == "HIGH"
    assert mock_client.models.generate_content.call_count == 3
    assert mock_sleep.call_count == 2


def test_draft_followup_returns_validated_model() -> None:
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(
        parsed=None,
        text=json.dumps(
            {
                "latest_activity_summary": "[Verified] BrandX expanded wholesale portal.",
                "suggested_message": (
                    "Hi Alex, thanks for connecting!\n\n"
                    "Noticed BrandX recently rolled out its wholesale portal. "
                    "Always interesting to see how growing brands handle B2B and DTC together."
                ),
            }
        ),
    )

    analyzer = ProspectAnalyzer(
        api_key="test",
        request_delay_sec=0.0,
        client=mock_client,
    )
    draft = analyzer.draft_followup(
        lead_row={"Full Name": "Alex Chen", "Role & Company": "Head of eCommerce @ BrandX"},
        post_accept_context={"snippets": [], "source_urls": []},
    )
    assert isinstance(draft, FollowUpDraft)
    assert "[Verified]" in draft.latest_activity_summary
    assert "Alex" in draft.suggested_message


def test_draft_suggested_message_returns_validated_model() -> None:
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(
        parsed=None,
        text=json.dumps(
            {
                "suggested_linkedin_message": (
                    "Hi Alex, really enjoyed seeing how BrandX approaches DTC growth "
                    "in Australia. Always great to connect with fellow eCommerce leaders."
                )
            }
        ),
    )

    analyzer = ProspectAnalyzer(
        api_key="test",
        request_delay_sec=0.0,
        client=mock_client,
    )
    draft = analyzer.draft_suggested_message(
        lead_row={
            "Full Name": "Alex Chen",
            "Role & Company": "Head of eCommerce @ BrandX",
            "8. Recommended Approach": "Hỏi thăm tự nhiên về tăng trưởng DTC tại Úc.",
        }
    )
    assert isinstance(draft, SuggestedMessageDraft)
    assert draft.suggested_linkedin_message.startswith("Hi Alex,")
    assert (
        mock_client.models.generate_content.call_args.kwargs["model"]
        == analyzer.discover_model
    )
