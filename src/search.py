"""Web X-ray search (Tavily & Serper.dev), URL normalization, blacklist checks, and Jina Reader."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import unicodedata
from typing import Any
from urllib.parse import quote, unquote, urlparse

import requests

logger = logging.getLogger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
SERPER_SEARCH_URL = "https://google.serper.dev/search"
JINA_READER_BASE = "https://r.jina.ai/"

TBS_TO_TAVILY_TIME_RANGE: dict[str, str] = {
    "qdr:d": "day",
    "qdr:w": "week",
    "qdr:m": "month",
    "qdr:m3": "month",
    "qdr:y": "year",
}

TAVILY_COMPANY_EXCLUDE_DOMAINS: list[str] = [
    "linkedin.com",
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
]

LINKEDIN_PROFILE_RE = re.compile(
    r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/([^/?#]+)(?:/([a-z]{2}(?:-[a-z]{2})?))?/?$",
    re.IGNORECASE,
)

# LinkedIn member-token URLs (/in/ACoAA...) are case-sensitive; lowercasing causes 404.
_LINKEDIN_MEMBER_ID_RE = re.compile(r"^ACoAA[A-Za-z0-9_-]{20,}$")
_INVALID_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_INVALID_LINKEDIN_SLUGS = frozenset(
    {
        "404",
        "unavailable",
        "null",
        "undefined",
        "none",
        "dir",
        "pub",
        "feed",
        "login",
        "signup",
        "signin",
        "authwall",
        "checkpoint",
        "mynetwork",
        "jobs",
        "company",
        "school",
        "profile",
        "in",
    }
)
_DEAD_LINKEDIN_TITLE_MARKERS = (
    "page not found",
    "profile not found",
    "this page doesn't exist",
    "this page doesn’t exist",
    "sign in",
    "sign up",
    "join linkedin",
    "log in or sign up",
    "linkedin login",
    "authwall",
    "security verification",
)
_DEAD_LINKEDIN_SNIPPET_MARKERS = (
    "this page doesn't exist",
    "this page doesn’t exist",
    "page not found",
    "profile not found",
    "this profile is not available",
    "profile is not available",
    "the profile you are looking for",
    "we couldn't find the page",
    "we couldn’t find the page",
    "check your url or return to linkedin home",
)
_INVALID_FULL_NAMES = frozenset(
    {
        "linkedin",
        "sign in",
        "sign up",
        "join linkedin",
        "page not found",
        "profile not found",
        "404",
        "profiles",
        "directory",
        "member",
        "error 404",
    }
)

EXCLUDED_COMPANY_DOMAINS = frozenset(
    {
        "linkedin.com",
        "facebook.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "youtube.com",
        "tiktok.com",
        "pinterest.com",
        "reddit.com",
        "zoominfo.com",
        "rocketreach.co",
        "apollo.io",
        "signalhire.com",
        "crunchbase.com",
        "glassdoor.com",
        "indeed.com",
        "wikipedia.org",
        "bloomberg.com",
        "pitchbook.com",
        "dnb.com",
        "contactout.com",
        "lusha.com",
        "yelp.com",
        "trustpilot.com",
    }
)


def normalize_linkedin_url(url: str) -> str | None:
    """Normalize a LinkedIn profile URL to canonical https://www.linkedin.com/in/<slug>.

    Returns None for non-profile URLs (/company/, /posts/, /jobs/, /dir/, etc.).
    """
    if not url:
        return None

    candidate = url.strip()
    if not candidate.startswith(("http://", "https://")):
        if "linkedin.com/" in candidate.lower():
            candidate = "https://" + candidate.lstrip("/")
        else:
            return None

    parsed = urlparse(candidate)
    host = parsed.netloc.lower()
    if not (host == "linkedin.com" or host.endswith(".linkedin.com")):
        return None

    path = parsed.path.rstrip("/")
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2 or parts[0].lower() != "in":
        return None

    raw_slug = parts[1].strip()
    if not raw_slug:
        return None

    # Allow /in/<slug> or /in/<slug>/<locale> (e.g. /en, /en-us); reject sub-pages like /overlay/
    if len(parts) >= 3:
        maybe_locale = parts[2].lower()
        if not re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", maybe_locale):
            return None

    if _LINKEDIN_MEMBER_ID_RE.fullmatch(raw_slug):
        slug = raw_slug
    else:
        if _INVALID_PERCENT_RE.search(raw_slug):
            return None

        decoded = raw_slug
        for _ in range(2):
            if "%" not in decoded:
                break
            if _INVALID_PERCENT_RE.search(decoded):
                return None
            try:
                unquoted = unquote(decoded, errors="strict")
            except UnicodeDecodeError:
                return None
            if unquoted == decoded:
                break
            decoded = unquoted

        decoded = unicodedata.normalize("NFC", decoded).strip()
        if len(decoded) < 3 or decoded.lower() in _INVALID_LINKEDIN_SLUGS:
            return None
        if ".." in decoded or all(ch in "-._~" for ch in decoded):
            return None
        if any(
            ch.isspace()
            or unicodedata.category(ch).startswith("C")
            or not (
                unicodedata.category(ch).startswith(("L", "N", "M"))
                or ch in "-._~"
            )
            for ch in decoded
        ):
            return None

        slug = quote(decoded.lower(), safe="-._~")

    return f"https://www.linkedin.com/in/{slug}"


def is_dead_linkedin_search_result(title: str, snippet: str) -> bool:
    """Return True when a search result looks like a 404, authwall, or placeholder page."""
    title_low = (title or "").strip().lower()
    snippet_low = (snippet or "").strip().lower()

    if not title_low:
        return True
    if re.search(r"\b404\b", title_low):
        return True
    if any(marker in title_low for marker in _DEAD_LINKEDIN_TITLE_MARKERS):
        return True
    if any(marker in snippet_low for marker in _DEAD_LINKEDIN_SNIPPET_MARKERS):
        return True

    full_name, _, _ = parse_linkedin_title(title)
    if not full_name or full_name.strip().lower() in _INVALID_FULL_NAMES:
        return True

    return False


def compute_lead_id(linkedin_url: str) -> str:
    """Compute a deterministic 12-character SHA-256 hex digest from a LinkedIn URL."""
    normalized = normalize_linkedin_url(linkedin_url) or linkedin_url.strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def extract_domain(url_or_domain: str) -> str:
    """Extract normalized lowercase hostname without leading 'www.'."""
    if not url_or_domain:
        return ""
    raw = url_or_domain.strip().lower()
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = parsed.netloc.split(":")[0].strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def is_domain_blacklisted(url_or_domain: str, blacklisted_domains: set[str]) -> bool:
    """Return True if domain matches a blacklisted domain exactly or as a subdomain."""
    domain = extract_domain(url_or_domain)
    if not domain or not blacklisted_domains:
        return False

    for blocked in blacklisted_domains:
        norm_blocked = extract_domain(blocked)
        if not norm_blocked:
            continue
        if domain == norm_blocked or domain.endswith("." + norm_blocked):
            return True
    return False


def _is_excluded_company_site(url: str) -> bool:
    domain = extract_domain(url)
    if not domain:
        return True
    for excluded in EXCLUDED_COMPANY_DOMAINS:
        if domain == excluded or domain.endswith("." + excluded):
            return True
    return False


def parse_linkedin_title(title: str) -> tuple[str, str, str]:
    """Heuristically parse Serper LinkedIn title into (full_name, role_hint, company_hint)."""
    if not title:
        return "", "", ""

    cleaned = re.sub(r"\s*[|\-–—]\s*LinkedIn.*$", "", title, flags=re.IGNORECASE).strip()
    parts = [p.strip() for p in re.split(r"\s+[-–—|]\s+", cleaned) if p.strip()]
    if not parts:
        return "", "", ""

    full_name = parts[0]
    role_hint = ""
    company_hint = ""

    if len(parts) >= 3:
        role_hint = parts[1]
        company_hint = parts[2]
    elif len(parts) == 2:
        role_part = parts[1]
        match = re.match(r"^(.+?)\s+(?:at|@)\s+(.+)$", role_part, flags=re.IGNORECASE)
        if match:
            role_hint = match.group(1).strip()
            company_hint = match.group(2).strip()
        else:
            role_hint = role_part

    return full_name, role_hint, company_hint


class SearchClient:
    """Client wrapping Tavily / Serper.dev search and Jina Reader text extraction."""

    def __init__(
        self,
        serper_api_key: str = "",
        tavily_api_key: str = "",
        provider: str = "auto",
        jina_api_key: str = "",
        jina_max_chars: int = 3500,
        timeout: int = 20,
        max_retries: int = 3,
        session: requests.Session | None = None,
        compact_enrich: bool | None = None,
    ) -> None:
        self.serper_api_key = serper_api_key
        self.tavily_api_key = tavily_api_key
        normalized_provider = (provider or "auto").strip().lower()
        if normalized_provider == "auto":
            self.provider = "tavily" if tavily_api_key else "serper"
        else:
            self.provider = normalized_provider
        self.jina_api_key = jina_api_key
        self.jina_max_chars = jina_max_chars
        self.timeout = timeout
        self.max_retries = max_retries
        self.compact_enrich = (
            (self.provider == "tavily") if compact_enrich is None else bool(compact_enrich)
        )
        self._injected_session = session
        self._thread_local = threading.local()

    def _get_session(self) -> requests.Session:
        """Return injected session (for tests) or a thread-local requests.Session."""
        if self._injected_session is not None:
            return self._injected_session
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._thread_local.session = sess
        return sess

    def tavily_search(
        self,
        query: str,
        max_results: int = 10,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
        time_range: str | None = None,
        search_depth: str = "basic",
    ) -> list[dict[str, Any]]:
        """Run a web search via Tavily API and normalize results to organic dict shape."""
        payload: dict[str, Any] = {
            "query": query[:400],
            "max_results": min(max(1, max_results), 20),
            "search_depth": search_depth,
            "include_answer": False,
        }
        if include_domains:
            payload["include_domains"] = include_domains
        if exclude_domains:
            payload["exclude_domains"] = exclude_domains
        if time_range:
            payload["time_range"] = time_range

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.tavily_api_key}",
        }

        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                response = self._get_session().post(
                    TAVILY_SEARCH_URL,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout,
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    wait = min(2**attempt, 8)
                    logger.warning(
                        "Tavily returned %s for query %r (attempt %d/%d); sleeping %ss",
                        response.status_code,
                        query,
                        attempt + 1,
                        self.max_retries,
                        wait,
                    )
                    if attempt < self.max_retries - 1:
                        time.sleep(wait)
                        continue
                response.raise_for_status()
                data = response.json()
                raw_results = data.get("results", [])
                if not isinstance(raw_results, list):
                    return []
                normalized: list[dict[str, Any]] = []
                for item in raw_results:
                    normalized.append(
                        {
                            "title": item.get("title", ""),
                            "link": item.get("url", ""),
                            "snippet": item.get("content", ""),
                            "date": item.get("published_date", ""),
                        }
                    )
                return normalized
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.max_retries - 1:
                    wait = min(2**attempt, 8)
                    logger.warning(
                        "Tavily request error for query %r (attempt %d/%d): %s",
                        query,
                        attempt + 1,
                        self.max_retries,
                        exc,
                    )
                    time.sleep(wait)
                    continue
                break

        logger.error("Tavily search failed for query %r: %s", query, last_exc)
        return []

    def web_search(
        self,
        query: str,
        num: int = 10,
        page: int = 1,
        tbs: str | None = None,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Dispatch search to the active provider (Tavily or Serper)."""
        if self.provider == "tavily":
            if page > 1:
                return []
            time_range = TBS_TO_TAVILY_TIME_RANGE.get(tbs) if tbs else None
            return self.tavily_search(
                query=query,
                max_results=num,
                include_domains=include_domains,
                exclude_domains=exclude_domains,
                time_range=time_range,
            )
        return self.serper_search(query=query, num=num, page=page, tbs=tbs)

    def serper_search(
        self,
        query: str,
        num: int = 10,
        page: int = 1,
        tbs: str | None = None,
    ) -> list[dict[str, Any]]:
        """Run a Google search via Serper.dev and return the organic results list."""
        payload: dict[str, Any] = {"q": query, "num": num, "page": page}
        if tbs:
            payload["tbs"] = tbs

        headers = {
            "X-API-KEY": self.serper_api_key,
            "Content-Type": "application/json",
        }

        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                response = self._get_session().post(
                    SERPER_SEARCH_URL,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout,
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    wait = min(2**attempt, 8)
                    logger.warning(
                        "Serper returned %s for query %r (attempt %d/%d); sleeping %ss",
                        response.status_code,
                        query,
                        attempt + 1,
                        self.max_retries,
                        wait,
                    )
                    if attempt < self.max_retries - 1:
                        time.sleep(wait)
                        continue
                response.raise_for_status()
                data = response.json()
                organic = data.get("organic", [])
                return organic if isinstance(organic, list) else []
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.max_retries - 1:
                    wait = min(2**attempt, 8)
                    logger.warning(
                        "Serper request error for query %r (attempt %d/%d): %s",
                        query,
                        attempt + 1,
                        self.max_retries,
                        exc,
                    )
                    time.sleep(wait)
                    continue
                break

        logger.error("Serper search failed for query %r: %s", query, last_exc)
        return []

    def fetch_jina_reader(self, url: str, max_chars: int | None = None) -> str:
        """Fetch clean text content of a URL using Jina Reader and truncate safely."""
        if not url:
            return ""

        limit = self.jina_max_chars if max_chars is None else max_chars
        headers = {"Accept": "text/plain"}
        if self.jina_api_key:
            headers["Authorization"] = f"Bearer {self.jina_api_key}"

        try:
            response = self._get_session().get(
                f"{JINA_READER_BASE}{url}",
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            text = (response.text or "").strip()
        except requests.RequestException as exc:
            logger.warning("Jina Reader failed for %s: %s", url, exc)
            return ""

        if limit > 0 and len(text) > limit:
            suffix = "\n...[truncated]"
            if limit <= len(suffix):
                return text[:limit]
            return text[: limit - len(suffix)] + suffix
        return text

    def xray_search_prospects(
        self,
        queries: list[dict[str, Any]],
        existing_lead_ids: set[str],
        blacklisted_urls: set[str],
        limit: int = 25,
        max_pages: int = 3,
    ) -> list[dict[str, Any]]:
        """Round-robin X-ray LinkedIn profile search across enabled Config queries."""
        if limit <= 0 or not queries:
            return []

        norm_blacklisted_urls: set[str] = set()
        for item in blacklisted_urls:
            norm = normalize_linkedin_url(item)
            if norm:
                norm_blacklisted_urls.add(norm)

        seen_ids = set(existing_lead_ids)
        candidates: list[dict[str, Any]] = []

        prepared_queries: list[dict[str, Any]] = []
        for q in queries:
            raw_query = str(q.get("query", "")).strip()
            if not raw_query:
                continue
            if self.provider == "tavily":
                full_query = re.sub(
                    r"\bsite:linkedin\.com(?:/in)?\b\s*",
                    "",
                    raw_query,
                    flags=re.IGNORECASE,
                ).strip()
                if not full_query:
                    continue
            elif "site:linkedin.com" not in raw_query.lower():
                full_query = f"site:linkedin.com/in {raw_query}"
            else:
                full_query = raw_query
            prepared_queries.append(
                {
                    "query": full_query,
                    "raw_query": raw_query,
                    "market": str(q.get("market", "")).strip(),
                }
            )

        if not prepared_queries:
            return []

        effective_max_pages = 1 if self.provider == "tavily" else max_pages
        per_query_num = 20 if self.provider == "tavily" else 10
        include_domains = ["linkedin.com"] if self.provider == "tavily" else None

        for page in range(1, effective_max_pages + 1):
            any_results_this_page = False
            for q_info in prepared_queries:
                if len(candidates) >= limit:
                    return candidates

                results = self.web_search(
                    q_info["query"],
                    num=per_query_num,
                    page=page,
                    include_domains=include_domains,
                )
                if results:
                    any_results_this_page = True

                for item in results:
                    link = str(item.get("link", "")).strip()
                    norm_url = normalize_linkedin_url(link)
                    if not norm_url:
                        continue
                    if norm_url in norm_blacklisted_urls:
                        continue

                    title = str(item.get("title", "")).strip()
                    snippet = str(item.get("snippet", "")).strip()
                    if is_dead_linkedin_search_result(title, snippet):
                        logger.debug(
                            "Skipping dead/placeholder LinkedIn result %s (%r)",
                            norm_url,
                            title,
                        )
                        continue

                    lead_id = compute_lead_id(norm_url)
                    if lead_id in seen_ids:
                        continue
                    seen_ids.add(lead_id)

                    full_name, role_hint, company_hint = parse_linkedin_title(title)

                    candidates.append(
                        {
                            "lead_id": lead_id,
                            "linkedin_url": norm_url,
                            "title": title,
                            "snippet": snippet,
                            "full_name": full_name,
                            "role_hint": role_hint,
                            "company_hint": company_hint,
                            "query": q_info["raw_query"],
                            "market_hint": q_info["market"],
                        }
                    )
                    if len(candidates) >= limit:
                        return candidates

            if not any_results_this_page:
                break

        return candidates

    def enrich_candidate(
        self,
        candidate: dict[str, Any],
        blacklisted_domains: set[str],
    ) -> dict[str, Any] | None:
        """Enrich a LinkedIn candidate with company site, news snippets, and Jina excerpts.

        Returns None if the discovered company website domain is blacklisted.
        """
        company_hint = str(candidate.get("company_hint", "")).strip()
        full_name = str(candidate.get("full_name", "")).strip()
        market_hint = str(candidate.get("market_hint", "")).strip()

        source_urls: list[str] = []
        li_url = str(candidate.get("linkedin_url", "")).strip()
        if li_url:
            source_urls.append(li_url)

        company_snippets: list[dict[str, Any]] = []
        news_snippets: list[dict[str, Any]] = []
        company_website = ""
        company_website_excerpt = ""
        news_article_excerpt = ""

        if company_hint and self.compact_enrich:
            market_part = (
                f"{market_hint.upper()} "
                if market_hint and market_hint.upper() in {"US", "AU", "CA"}
                else ""
            )
            company_query = (
                f'"{company_hint}" {market_part}'
                "website OR ecommerce OR Shopify OR launch OR news"
            )
            combined_results = self.web_search(
                company_query,
                num=6,
                exclude_domains=(
                    TAVILY_COMPANY_EXCLUDE_DOMAINS
                    if self.provider == "tavily"
                    else None
                ),
            )
            company_snippets = combined_results

            for item in combined_results:
                link = str(item.get("link", "")).strip()
                if not link:
                    continue
                if is_domain_blacklisted(link, blacklisted_domains):
                    logger.info(
                        "Skipping candidate %s: domain %s is blacklisted",
                        li_url,
                        extract_domain(link),
                    )
                    return None
                if not company_website and not _is_excluded_company_site(link):
                    company_website = link

            if company_website:
                if company_website not in source_urls:
                    source_urls.append(company_website)
                company_website_excerpt = self.fetch_jina_reader(
                    company_website, max_chars=self.jina_max_chars
                )

            news_snippets = [
                item
                for item in combined_results
                if str(item.get("link", "")).strip()
                and str(item.get("link", "")).strip() != company_website
            ]
            for item in news_snippets:
                link = str(item.get("link", "")).strip()
                if link and link not in source_urls:
                    source_urls.append(link)
        else:
            if company_hint:
                company_query = f'"{company_hint}" official website'
                if market_hint and market_hint.upper() in {"US", "AU", "CA"}:
                    company_query += f" {market_hint.upper()}"
                company_snippets = self.web_search(
                    company_query,
                    num=5,
                    exclude_domains=(
                        TAVILY_COMPANY_EXCLUDE_DOMAINS
                        if self.provider == "tavily"
                        else None
                    ),
                )

                for item in company_snippets:
                    link = str(item.get("link", "")).strip()
                    if not link:
                        continue
                    if is_domain_blacklisted(link, blacklisted_domains):
                        logger.info(
                            "Skipping candidate %s: domain %s is blacklisted",
                            li_url,
                            extract_domain(link),
                        )
                        return None
                    if not company_website and not _is_excluded_company_site(link):
                        company_website = link

                if company_website:
                    if company_website not in source_urls:
                        source_urls.append(company_website)
                    company_website_excerpt = self.fetch_jina_reader(
                        company_website, max_chars=self.jina_max_chars
                    )

                news_query = f'"{company_hint}" (launch OR funding OR expansion OR hiring OR Shopify OR ecommerce)'
                news_snippets = self.web_search(news_query, num=5, tbs="qdr:y")
            elif full_name:
                news_query = f'"{full_name}" (ecommerce OR Shopify OR interview OR launch)'
                news_snippets = self.web_search(news_query, num=5)

            company_domain = extract_domain(company_website)
            for item in news_snippets:
                link = str(item.get("link", "")).strip()
                if not link:
                    continue
                if is_domain_blacklisted(link, blacklisted_domains):
                    continue
                if link not in source_urls:
                    source_urls.append(link)
                if (
                    not news_article_excerpt
                    and link != company_website
                    and not _is_excluded_company_site(link)
                    and extract_domain(link) != company_domain
                ):
                    news_article_excerpt = self.fetch_jina_reader(link, max_chars=1500)

        enriched = dict(candidate)
        enriched.update(
            {
                "company_website": company_website,
                "company_snippets": company_snippets,
                "company_website_excerpt": company_website_excerpt,
                "news_snippets": news_snippets,
                "news_article_excerpt": news_article_excerpt,
                "source_urls": source_urls,
            }
        )
        return enriched

    def fetch_post_accept_activity(
        self,
        full_name: str,
        role_and_company: str,
        linkedin_url: str,
    ) -> dict[str, Any]:
        """Search recent activity/news for a prospect after they accept a connection."""
        company = ""
        if "@" in role_and_company:
            company = role_and_company.split("@", 1)[1].strip()
            # Drop trailing market tag like "(US)" if present
            company = re.sub(r"\s*\([^)]*\)\s*$", "", company).strip()

        if full_name and company:
            query = f'"{full_name}" "{company}"'
        elif full_name:
            query = f'"{full_name}" linkedin'
        else:
            query = f'"{company}"'

        snippets = self.web_search(query, num=5, tbs="qdr:m3")
        if not snippets:
            snippets = self.web_search(query, num=5)

        source_urls: list[str] = []
        if linkedin_url:
            source_urls.append(linkedin_url)

        article_excerpt = ""
        for item in snippets:
            link = str(item.get("link", "")).strip()
            if not link:
                continue
            if link not in source_urls:
                source_urls.append(link)
            if not article_excerpt and not _is_excluded_company_site(link):
                article_excerpt = self.fetch_jina_reader(link, max_chars=2000)

        return {
            "snippets": snippets,
            "article_excerpt": article_excerpt,
            "source_urls": source_urls,
        }
