"""Tests for URL normalization, blacklist checks, Jina truncation, and X-ray search."""

from __future__ import annotations

from unittest.mock import MagicMock

import requests

from src.search import (
    SearchClient,
    compute_lead_id,
    extract_domain,
    is_domain_blacklisted,
    normalize_linkedin_url,
    parse_linkedin_title,
)


def test_normalize_linkedin_url_variants() -> None:
    expected = "https://www.linkedin.com/in/alex-chen"
    assert normalize_linkedin_url("https://au.linkedin.com/in/Alex-Chen/?trk=abc") == expected
    assert normalize_linkedin_url("http://ca.linkedin.com/in/alex-chen/en#top") == expected
    assert normalize_linkedin_url("https://www.linkedin.com/in/alex-chen/") == expected
    assert normalize_linkedin_url("linkedin.com/in/alex-chen") == expected


def test_normalize_linkedin_url_rejects_non_profiles() -> None:
    assert normalize_linkedin_url("https://www.linkedin.com/company/brandx") is None
    assert normalize_linkedin_url("https://www.linkedin.com/posts/alex-chen_activity") is None
    assert normalize_linkedin_url("https://www.linkedin.com/jobs/view/123") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/alex-chen/overlay/photo") is None
    assert normalize_linkedin_url("https://example.com/in/alex-chen") is None


def test_compute_lead_id_is_deterministic() -> None:
    a = compute_lead_id("https://au.linkedin.com/in/Alex-Chen?ref=1")
    b = compute_lead_id("https://www.linkedin.com/in/alex-chen/")
    assert a == b
    assert len(a) == 12


def test_extract_domain_and_blacklist_matching() -> None:
    assert extract_domain("https://www.BrandX.example.com/about") == "brandx.example.com"
    assert extract_domain("shop.brandx.com:443/products") == "shop.brandx.com"

    blocked = {"brandx.com", "https://www.blocked-co.example"}
    assert is_domain_blacklisted("https://brandx.com/store", blocked) is True
    assert is_domain_blacklisted("https://shop.brandx.com", blocked) is True
    assert is_domain_blacklisted("https://mybrandx.com", blocked) is False
    assert is_domain_blacklisted("https://sub.blocked-co.example", blocked) is True


def test_parse_linkedin_title_variants() -> None:
    assert parse_linkedin_title(
        "Alex Chen - Head of eCommerce - BrandX | LinkedIn"
    ) == ("Alex Chen", "Head of eCommerce", "BrandX")
    assert parse_linkedin_title(
        "Maya Patel - CEO at GrowthShop - LinkedIn"
    ) == ("Maya Patel", "CEO", "GrowthShop")
    assert parse_linkedin_title(
        "Sam Lee - Founder & Director | LinkedIn"
    ) == ("Sam Lee", "Founder & Director", "")


def test_jina_reader_truncates_and_handles_errors() -> None:
    session = MagicMock()
    long_resp = MagicMock()
    long_resp.text = "A" * 5000
    long_resp.raise_for_status.return_value = None
    session.get.return_value = long_resp

    client = SearchClient(serper_api_key="test", jina_max_chars=3500, session=session)
    content = client.fetch_jina_reader("https://brandx.example.com")
    assert len(content) <= 3500
    assert content.endswith("...[truncated]")

    # Graceful fallback on HTTP failure
    session.get.side_effect = requests.HTTPError("403 Forbidden")
    assert client.fetch_jina_reader("https://blocked.example.com") == ""


def test_xray_search_round_robin_dedup_and_blacklist() -> None:
    session = MagicMock()

    def fake_post(url, headers, json, timeout):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        q = json["q"]
        page = json["page"]
        if page > 1:
            resp.json.return_value = {"organic": []}
            return resp

        if "Australia" in q:
            resp.json.return_value = {
                "organic": [
                    {
                        "title": "Existing Person - CEO - OldCo | LinkedIn",
                        "link": "https://au.linkedin.com/in/existing-person",
                        "snippet": "Already in sheet",
                    },
                    {
                        "title": "Blocked Person - CTO - SkipCo | LinkedIn",
                        "link": "https://au.linkedin.com/in/blocked-person",
                        "snippet": "In blacklist",
                    },
                    {
                        "title": "Alice AU - Head of eCommerce - BrandAU | LinkedIn",
                        "link": "https://au.linkedin.com/in/alice-au?trk=1",
                        "snippet": "AU ecommerce leader",
                    },
                    {
                        "title": "BrandAU Company Page | LinkedIn",
                        "link": "https://www.linkedin.com/company/brandau",
                        "snippet": "Not a profile",
                    },
                ]
            }
        else:
            resp.json.return_value = {
                "organic": [
                    {
                        "title": "Bob US - Founder - BrandUS | LinkedIn",
                        "link": "https://www.linkedin.com/in/bob-us",
                        "snippet": "US founder",
                    },
                    {
                        # Duplicate of Alice AU across queries
                        "title": "Alice AU - Head of eCommerce - BrandAU | LinkedIn",
                        "link": "https://www.linkedin.com/in/alice-au/",
                        "snippet": "Duplicate across query",
                    },
                ]
            }
        return resp

    session.post.side_effect = fake_post
    client = SearchClient(serper_api_key="test", session=session)

    existing_id = compute_lead_id("https://www.linkedin.com/in/existing-person")
    results = client.xray_search_prospects(
        queries=[
            {"query": '"Head of eCommerce" Australia', "market": "AU"},
            {"query": '"Founder" "United States"', "market": "US"},
        ],
        existing_lead_ids={existing_id},
        blacklisted_urls={"https://www.linkedin.com/in/blocked-person"},
        limit=10,
        max_pages=2,
    )

    assert [r["linkedin_url"] for r in results] == [
        "https://www.linkedin.com/in/alice-au",
        "https://www.linkedin.com/in/bob-us",
    ]
    assert results[0]["market_hint"] == "AU"
    assert results[1]["market_hint"] == "US"


def test_enrich_candidate_skips_blacklisted_company_domain() -> None:
    session = MagicMock()

    def fake_post(url, headers, json, timeout):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = {
            "organic": [
                {
                    "title": "BrandX Official Site",
                    "link": "https://shop.brandx.example.com",
                    "snippet": "Official store",
                }
            ]
        }
        return resp

    session.post.side_effect = fake_post
    client = SearchClient(serper_api_key="test", session=session)

    enriched = client.enrich_candidate(
        candidate={
            "linkedin_url": "https://www.linkedin.com/in/alex-chen",
            "full_name": "Alex Chen",
            "company_hint": "BrandX",
            "market_hint": "AU",
        },
        blacklisted_domains={"brandx.example.com"},
    )
    assert enriched is None
