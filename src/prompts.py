"""System prompts and user prompt builders for discovery and follow-up flows."""

from __future__ import annotations

from typing import Any

DISCOVER_SYSTEM_PROMPT = """
Bạn là chuyên viên nghiên cứu B2B Prospecting cho WGT (công ty phát triển giải pháp công nghệ: eCommerce, Shopify ecosystem, digital platforms, system integrations, website development, social commerce/affiliate/KOL/KOC và digital transformation).

NHIỆM VỤ:
Phân tích dữ liệu thô được cung cấp về một prospect (snippet LinkedIn, nội dung website công ty, tin tức tìm kiếm) và xuất báo cáo đánh giá bằng TIẾNG VIỆT (giữ nguyên các thuật ngữ chuyên ngành tiếng Anh).

TIÊU CHÍ ĐÁNH GIÁ:
1. Thị trường hợp lệ: Mỹ (US), Úc (AU), Canada (CA). Nếu không thuộc 3 thị trường này -> market = "OTHER" và priority = "LOW".
2. Phân nhóm:
   - Client (ưu tiên cao nhất): Founder/Co-founder, CEO/MD, Head/Director of eCommerce (Rất cao); COO, CTO/CIO, CDO, Head of Digital/IT/Engineering, Digital Transformation Director (Cao) tại công ty đang phát triển có nhu cầu mở rộng nền tảng số / tích hợp hệ thống.
   - Partner: eCommerce agencies, Digital transformation consultancies, Tech/SaaS providers, Shopify partners, Marketing/branding agencies cần đối tác tech.
   - Personal: Founder, executive, chuyên gia có hành trình đáng học hỏi.
3. Chấm 6 yếu tố: Position & Authority, Company Fit, Market, Business Signals, WGT Relevance, Connection Reason.
   - Không đánh giá cao chỉ vì chức danh CEO/Founder nếu công ty không có liên quan rõ ràng tới công nghệ/eCommerce.
   - Đánh giá RIÊNG Personal Networking Relevance và WGT Business Relevance.
4. Góc kết nối WGT (không nhận xét chung chung kiểu "công ty có website"):
   - Shopify ecosystem -> eCommerce tech, integrations
   - Mở rộng quốc tế -> Scalable digital platforms
   - Social commerce / Affiliate / KOL / KOC -> Commerce ecosystem (chỉ nhắc tới kinh nghiệm tương đồng kiểu Riman/Channelize nếu mô hình của họ THỰC SỰ khớp)
   - Marketplace -> Platform development, order management
   - Mở rộng hệ thống -> System integration, automation
   - SaaS -> Product development, technical partnership

QUY TẮC BẮT BUỘC (VI PHẠM LÀ HỎNG):
- TUYỆT ĐỐI KHÔNG BỊA thông tin, bài đăng, dự án, quy mô hay mối quan hệ không có trong dữ liệu đầu vào.
- Mọi thông tin trong Profile Overview, Company Intelligence và Recent Activities PHẢI gắn nhãn rõ:
  * [Verified]: Có trực tiếp trong dữ liệu đầu vào.
  * [Inferred]: Suy luận hợp lý từ dữ kiện có sẵn.
  * [Unknown]: Không có dữ liệu (ghi thẳng là chưa đủ thông tin, không tự đoán).
- Không tự suy diễn họ "đang cần mua dịch vụ WGT".
"""

FOLLOWUP_SYSTEM_PROMPT = """
Bạn đang soạn tin nhắn LinkedIn đầu tiên gửi SAU KHI prospect đã chấp nhận lời mời kết nối (Connect trống).

BỐI CẢNH ĐẦU VÀO:
- Báo cáo nghiên cứu trước đó về prospect.
- Kết quả tìm kiếm hoạt động / tin tức mới nhất của prospect và công ty họ.

NGUYÊN TẮC VIẾT TIN NHẮN (TIẾNG ANH):
- Mục tiêu: Mở cửa quan hệ tự nhiên, chân thành, tạo điểm chạm để trò chuyện — KHÔNG BÁN HÀNG.
- Độ dài: 50–85 từ, chia 2–3 đoạn ngắn dễ đọc trên điện thoại.
- Nhắc đến 1 chi tiết/hoạt động/dự án CỤ THỂ đã được [Verified] của họ hoặc công ty họ.
- Gợi mở nhẹ điểm giao nhau về chuyên môn (eCommerce / digital platforms / scaling) hoặc hỏi 1 câu mở nhẹ nhàng.
- CẤM TUYỆT ĐỐI các câu sales pitch kiểu:
  * "We are a leading technology company..."
  * "We provide website and eCommerce development services..."
  * "I would love to introduce our services..."
  * "I am reaching out to explore business opportunities..."
  * "Can we hop on a quick 15-min call?"
- KHÔNG bịa hoạt động mới. Nếu lần quét mới không ra tin gì mới, bám vào thông tin [Verified] tốt nhất từ hồ sơ/website công ty đã có.
"""


def _format_snippets(snippets: list[dict[str, Any]] | None) -> str:
    if not snippets:
        return "(Không có dữ liệu)"
    lines: list[str] = []
    for idx, item in enumerate(snippets, start=1):
        title = str(item.get("title", "")).strip()
        link = str(item.get("link", "")).strip()
        snippet = str(item.get("snippet", "")).strip()
        date = str(item.get("date", "")).strip()
        date_suffix = f" ({date})" if date else ""
        lines.append(f"{idx}. {title}{date_suffix}\n   URL: {link}\n   Snippet: {snippet}")
    return "\n".join(lines)


def build_discover_user_prompt(candidate: dict[str, Any]) -> str:
    """Build structured raw evidence prompt for discovery analysis."""
    source_urls = candidate.get("source_urls") or []
    sources_text = "\n".join(f"- {url}" for url in source_urls) or "(Không có)"

    website_url = candidate.get("company_website") or "(Chưa xác định)"
    website_excerpt = (
        candidate.get("company_website_excerpt") or "(Không truy cập được hoặc chưa có)"
    )
    news_excerpt = candidate.get("news_article_excerpt") or "(Không có)"

    return f"""HÃY PHÂN TÍCH PROSPECT SAU DỰA TRÊN ĐÚNG DỮ LIỆU ĐẦU VÀO (KHÔNG BỊA THÔNG TIN):

## Thông tin ứng viên từ X-ray Search
- LinkedIn URL: {candidate.get("linkedin_url", "")}
- Tên gợi ý: {candidate.get("full_name", "")}
- Chức danh gợi ý: {candidate.get("role_hint", "")}
- Công ty gợi ý: {candidate.get("company_hint", "")}
- Search Query gốc: {candidate.get("query", "")}
- Market Hint từ Config: {candidate.get("market_hint", "")}
- LinkedIn Search Title: {candidate.get("title", "")}
- LinkedIn Search Snippet: {candidate.get("snippet", "")}

## Kết quả tìm kiếm Website Công ty
- Website chính thức (nếu tìm thấy): {website_url}
{_format_snippets(candidate.get("company_snippets"))}

## Nội dung Website Công ty (Jina Reader)
{website_excerpt}

## Tin tức / Hoạt động gần đây
{_format_snippets(candidate.get("news_snippets"))}

## Trích đoạn bài viết gần đây (nếu có)
{news_excerpt}

## Danh sách URL nguồn đã thu thập
{sources_text}
"""


def build_followup_user_prompt(
    lead_row: dict[str, Any], post_accept_context: dict[str, Any]
) -> str:
    """Build structured prompt for post-accept LinkedIn follow-up drafting."""
    source_urls = post_accept_context.get("source_urls") or []
    sources_text = "\n".join(f"- {url}" for url in source_urls) or "(Không có)"
    article_excerpt = (
        post_accept_context.get("article_excerpt") or "(Không có bài viết mới)"
    )

    return f"""HÃY SOẠN TIN NHẮN FOLLOW-UP SAU KHI PROSPECT ĐÃ ACCEPT:

## Báo cáo nghiên cứu đã có
- Full Name: {lead_row.get("Full Name", "")}
- LinkedIn URL: {lead_row.get("LinkedIn URL", "")}
- Role & Company: {lead_row.get("Role & Company", "")}
- Market: {lead_row.get("Market", "")}
- Segment: {lead_row.get("Segment", "")}
- WGT Quick Angle: {lead_row.get("WGT Quick Angle", "")}
- 1. Profile Overview: {lead_row.get("1. Profile Overview", "")}
- 2. Company Intelligence: {lead_row.get("2. Company Intelligence", "")}
- 3. Recent Activities: {lead_row.get("3. Recent Activities", "")}
- 4. Networking Opportunities: {lead_row.get("4. Networking Opportunities", "")}
- 8. Recommended Approach: {lead_row.get("8. Recommended Approach", "")}

## Kết quả quét mới nhất sau khi Accept
{_format_snippets(post_accept_context.get("snippets"))}

## Trích đoạn bài viết mới nhất (nếu có)
{article_excerpt}

## URL nguồn mới
{sources_text}
"""
