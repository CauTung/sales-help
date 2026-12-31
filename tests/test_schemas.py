"""Tests for Pydantic schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.schemas import FollowUpDraft, ProspectReport, SuggestedMessageDraft


def _valid_report_payload() -> dict:
    return {
        "full_name": "Alex Chen",
        "linkedin_url": "https://www.linkedin.com/in/alex-chen",
        "role_and_company": "Head of eCommerce @ BrandX",
        "market": "AU",
        "segment": "Client",
        "priority": "HIGH",
        "wgt_quick_angle": "BrandX đang mở rộng kênh Shopify Plus tại Úc. Phù hợp trao đổi về tối ưu tích hợp hệ thống.",
        "profile_overview": "[Verified] Head of eCommerce tại BrandX. [Unknown] Số năm kinh nghiệm.",
        "company_intelligence": "[Verified] BrandX bán sản phẩm tiêu dùng qua Shopify.",
        "recent_activities": "[Unknown] Chưa có tin tức mới trong dữ liệu đầu vào.",
        "networking_opportunities": "Điểm giao nhau về Shopify ecosystem và system integrations.",
        "personal_relevance": "Kinh nghiệm dẫn dắt tăng trưởng eCommerce tại thị trường Úc.",
        "wgt_business_relevance": "Tiềm năng trở thành khách hàng cần mở rộng nền tảng số.",
        "priority_assessment": "Position cao, Market AU, Company Fit tốt -> HIGH.",
        "recommended_approach": "Hỏi thăm về trải nghiệm mở rộng kênh bán hàng trực tuyến.",
        "suggested_linkedin_message": "Hi Alex, saw BrandX's recent Shopify Plus expansion in Australia—always interesting to follow how DTC teams scale operations there. Would love to connect!",
        "sources_and_verification": [
            "https://www.linkedin.com/in/alex-chen",
            "https://brandx.example.com",
        ],
    }


def test_prospect_report_valid() -> None:
    report = ProspectReport.model_validate(_valid_report_payload())
    assert report.full_name == "Alex Chen"
    assert report.market == "AU"
    assert report.priority == "HIGH"
    assert len(report.sources_and_verification) == 2


@pytest.mark.parametrize(
    "field,bad_value",
    [
        ("market", "SG"),
        ("priority", "URGENT"),
        ("segment", "Vendor"),
    ],
)
def test_prospect_report_rejects_invalid_literals(field: str, bad_value: str) -> None:
    payload = _valid_report_payload()
    payload[field] = bad_value
    with pytest.raises(ValidationError):
        ProspectReport.model_validate(payload)


def test_followup_draft_valid_and_missing_field() -> None:
    draft = FollowUpDraft(
        latest_activity_summary="[Verified] BrandX launched a new AU storefront.",
        suggested_message="Hi Alex, thanks for connecting! Saw BrandX recently expanded its AU storefront.",
    )
    assert "Alex" in draft.suggested_message

    with pytest.raises(ValidationError):
        FollowUpDraft.model_validate({"latest_activity_summary": "Only one field"})


def test_suggested_message_draft_valid_and_missing_field() -> None:
    draft = SuggestedMessageDraft(
        suggested_linkedin_message="Hi Alex, noticed BrandX growing on Shopify Plus in Australia. Would love to connect!"
    )
    assert draft.suggested_linkedin_message.startswith("Hi Alex,")

    with pytest.raises(ValidationError):
        SuggestedMessageDraft.model_validate({})
