"""Tests for URL normalization, blacklist checks, Jina truncation, and X-ray search."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import requests

from src.search import (
    TAVILY_SEARCH_URL,
    SearchClient,
    compute_lead_id,
    extract_domain,
    is_dead_linkedin_search_result,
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


def test_normalize_linkedin_url_percent_encoding_unicode_and_member_id() -> None:
    # Lowercase percent-encoding is normalized to RFC 3986 uppercase hex
    assert (
        normalize_linkedin_url(
            "https://www.linkedin.com/in/jo%c3%a3o-marcos-rodrigues-33a29016a"
        )
        == "https://www.linkedin.com/in/jo%C3%A3o-marcos-rodrigues-33a29016a"
    )
    # Uppercase accented UTF-8 percent-encoding is lowercased as Unicode then re-encoded uppercase
    assert (
        normalize_linkedin_url("https://www.linkedin.com/in/Jo%C3%83o-Marcos")
        == "https://www.linkedin.com/in/jo%C3%A3o-marcos"
    )
    # Raw Unicode (NFC) and decomposed Unicode (NFD) converge to the same canonical URL
    assert (
        normalize_linkedin_url(
            "https://www.linkedin.com/in/joão-marcos-rodrigues-33a29016a"
        )
        == "https://www.linkedin.com/in/jo%C3%A3o-marcos-rodrigues-33a29016a"
    )
    assert (
        normalize_linkedin_url("https://www.linkedin.com/in/joa\u0303o-marcos")
        == "https://www.linkedin.com/in/jo%C3%A3o-marcos"
    )
    # Double-encoded slug is unwrapped and re-encoded once
    assert (
        normalize_linkedin_url("https://www.linkedin.com/in/jo%25C3%25A3o-marcos")
        == "https://www.linkedin.com/in/jo%C3%A3o-marcos"
    )
    # Case-sensitive LinkedIn member ID token keeps exact casing
    assert (
        normalize_linkedin_url(
            "https://www.linkedin.com/in/ACoAAABcDeFgHiJkLmNoPqRsTuVwXyZ1234"
        )
        == "https://www.linkedin.com/in/ACoAAABcDeFgHiJkLmNoPqRsTuVwXyZ1234"
    )


def test_normalize_linkedin_url_rejects_malformed_and_reserved_slugs() -> None:
    assert normalize_linkedin_url("https://www.linkedin.com/in/jo%c3") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/bad%ZZslug") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/john%20doe") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/404") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/unavailable") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/dir") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/pub") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/ab") is None


def test_is_dead_linkedin_search_result_and_xray_filters_them() -> None:
    assert is_dead_linkedin_search_result("", "Some snippet") is True
    assert is_dead_linkedin_search_result("404 Page Not Found | LinkedIn", "") is True
    assert is_dead_linkedin_search_result("Page not found | LinkedIn", "") is True
    assert is_dead_linkedin_search_result("Sign In | LinkedIn", "") is True
    assert (
        is_dead_linkedin_search_result(
            "Alex Chen - CEO - BrandX | LinkedIn",
            "This page doesn't exist. Check your URL or return to LinkedIn home.",
        )
        is True
    )
    assert (
        is_dead_linkedin_search_result(
            "Alex Chen - Head of eCommerce - BrandX | LinkedIn",
            "Leads Shopify Plus growth in Australia.",
        )
        is False
    )

    session = MagicMock()
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "results": [
            {
                "title": "Page not found | LinkedIn",
                "url": "https://www.linkedin.com/in/dead-profile-404",
                "content": "This page doesn't exist.",
            },
            {
                "title": "Sign In | LinkedIn",
                "url": "https://www.linkedin.com/in/authwall-user",
                "content": "Log in to view this profile.",
            },
            {
                "title": "",
                "url": "https://www.linkedin.com/in/empty-title-user",
                "content": "No title available.",
            },
            {
                "title": "Real Lead - Head of eCommerce - BrandAU | LinkedIn",
                "url": "https://au.linkedin.com/in/real-lead",
                "content": "Active profile.",
            },
        ]
    }
    session.post.return_value = resp

    client = SearchClient(tavily_api_key="tvly-test", provider="tavily", session=session)
    results = client.xray_search_prospects(
        queries=[{"query": "Shopify AU", "market": "AU"}],
        existing_lead_ids=set(),
        blacklisted_urls=set(),
        limit=10,
    )
    assert [r["linkedin_url"] for r in results] == [
        "https://www.linkedin.com/in/real-lead"
    ]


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


def test_tavily_search_normalizes_and_retries_429() -> None:
    session = MagicMock()
    resp_429 = MagicMock()
    resp_429.status_code = 429
    resp_ok = MagicMock()
    resp_ok.status_code = 200
    resp_ok.raise_for_status.return_value = None
    resp_ok.json.return_value = {
        "results": [
            {
                "title": "Alex Chen - Head of eCommerce - BrandX | LinkedIn",
                "url": "https://au.linkedin.com/in/alex-chen",
                "content": "Leads Shopify Plus growth at BrandX.",
                "published_date": "2026-12-01",
            }
        ]
    }
    session.post.side_effect = [resp_429, resp_ok]

    client = SearchClient(
        tavily_api_key="tvly-test-key",
        provider="tavily",
        max_retries=3,
        session=session,
    )
    with patch("src.search.time.sleep") as mock_sleep:
        results = client.web_search(
            '"Head of eCommerce" Shopify Australia',
            num=15,
            page=1,
            tbs="qdr:m3",
            include_domains=["linkedin.com"],
        )

    assert mock_sleep.call_count == 1
    assert session.post.call_count == 2
    call_url = session.post.call_args.args[0]
    call_kwargs = session.post.call_args.kwargs
    assert call_url == TAVILY_SEARCH_URL
    assert call_kwargs["headers"]["Authorization"] == "Bearer tvly-test-key"
    assert call_kwargs["json"]["include_domains"] == ["linkedin.com"]
    assert call_kwargs["json"]["time_range"] == "month"
    assert call_kwargs["json"]["max_results"] == 15
    assert results == [
        {
            "title": "Alex Chen - Head of eCommerce - BrandX | LinkedIn",
            "link": "https://au.linkedin.com/in/alex-chen",
            "snippet": "Leads Shopify Plus growth at BrandX.",
            "date": "2026-12-01",
        }
    ]
    # Tavily ignores page > 1
    assert client.web_search("query", num=10, page=2) == []


def test_xray_search_tavily_strips_site_operator_and_uses_include_domains() -> None:
    session = MagicMock()
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "results": [
            {
                "title": "Alice AU - Head of eCommerce - BrandAU | LinkedIn",
                "url": "https://au.linkedin.com/in/alice-au?trk=1",
                "content": "AU ecommerce leader",
            },
            {
                "title": "BrandAU Company | LinkedIn",
                "url": "https://www.linkedin.com/company/brandau",
                "content": "Company page should be ignored",
            },
            {
                "title": "Blocked - CTO - SkipCo | LinkedIn",
                "url": "https://www.linkedin.com/in/blocked-user",
                "content": "Blacklisted",
            },
        ]
    }
    session.post.return_value = resp

    client = SearchClient(tavily_api_key="tvly-test", provider="auto", session=session)
    assert client.provider == "tavily"

    results = client.xray_search_prospects(
        queries=[
            {
                "query": 'site:linkedin.com/in "Head of eCommerce" Shopify Australia',
                "market": "AU",
            }
        ],
        existing_lead_ids=set(),
        blacklisted_urls={"https://www.linkedin.com/in/blocked-user"},
        limit=5,
        max_pages=3,
    )

    # Should only call page 1 once for Tavily
    assert session.post.call_count == 1
    sent_payload = session.post.call_args.kwargs["json"]
    assert "site:linkedin.com" not in sent_payload["query"]
    assert sent_payload["include_domains"] == ["linkedin.com"]
    assert sent_payload["max_results"] == 20
    assert [r["linkedin_url"] for r in results] == [
        "https://www.linkedin.com/in/alice-au"
    ]


def test_enrich_candidate_compact_tavily_uses_single_search() -> None:
    session = MagicMock()
    search_resp = MagicMock()
    search_resp.status_code = 200
    search_resp.raise_for_status.return_value = None
    search_resp.json.return_value = {
        "results": [
            {
                "title": "BrandX Official Store",
                "url": "https://brandx.example.com",
                "content": "DTC Shopify Plus storefront.",
            },
            {
                "title": "BrandX Launches AU Warehouse",
                "url": "https://news.example.com/brandx-au",
                "content": "BrandX expanded logistics in Sydney.",
            },
        ]
    }
    session.post.return_value = search_resp
    jina_resp = MagicMock()
    jina_resp.text = "BrandX website homepage content"
    jina_resp.raise_for_status.return_value = None
    session.get.return_value = jina_resp

    client = SearchClient(
        tavily_api_key="tvly-test",
        provider="tavily",
        compact_enrich=True,
        session=session,
    )
    enriched = client.enrich_candidate(
        candidate={
            "linkedin_url": "https://www.linkedin.com/in/alex-chen",
            "full_name": "Alex Chen",
            "company_hint": "BrandX",
            "market_hint": "AU",
        },
        blacklisted_domains={"blocked.example.com"},
    )
    assert enriched is not None
    assert session.post.call_count == 1
    assert session.get.call_count == 1
    assert enriched["company_website"] == "https://brandx.example.com"
    assert len(enriched["news_snippets"]) == 1
    assert "https://news.example.com/brandx-au" in enriched["source_urls"]


def test_enrich_candidate_non_compact_uses_two_searches() -> None:
    session = MagicMock()
    search_resp = MagicMock()
    search_resp.status_code = 200
    search_resp.raise_for_status.return_value = None
    search_resp.json.return_value = {
        "results": [
            {
                "title": "BrandX Official Store",
                "url": "https://brandx.example.com",
                "content": "DTC Shopify Plus storefront.",
            }
        ]
    }
    session.post.return_value = search_resp
    jina_resp = MagicMock()
    jina_resp.text = "Homepage"
    jina_resp.raise_for_status.return_value = None
    session.get.return_value = jina_resp

    client = SearchClient(
        tavily_api_key="tvly-test",
        provider="tavily",
        compact_enrich=False,
        session=session,
    )
    enriched = client.enrich_candidate(
        candidate={
            "linkedin_url": "https://www.linkedin.com/in/alex-chen",
            "full_name": "Alex Chen",
            "company_hint": "BrandX",
            "market_hint": "AU",
        },
        blacklisted_domains=set(),
    )
    assert enriched is not None
    assert session.post.call_count == 2
