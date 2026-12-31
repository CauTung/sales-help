"""Google Sheets client via gspread and Service Account authentication."""

from __future__ import annotations

import base64
import binascii
import json
import logging
from pathlib import Path
from typing import Any

import gspread
from gspread.exceptions import WorksheetNotFound

from src.schemas import FollowUpDraft, ProspectReport
from src.search import compute_lead_id, extract_domain, normalize_linkedin_url

logger = logging.getLogger(__name__)

LEADS_TAB = "Leads"
CONFIG_TAB = "Config"
BLACKLIST_TAB = "Blacklist"
LOGS_TAB = "Logs"
GUIDE_TAB = "Hướng dẫn"

GUIDE_ROWS: list[list[str]] = [
    ["🤖 HƯỚNG DẪN SỬ DỤNG — LINKEDIN B2B PROSPECTING CRM", "", "", "", ""],
    [
        "An toàn tuyệt đối: Hệ thống tìm lead công khai & cập nhật trực tiếp trên Google Sheets — KHÔNG đăng nhập và KHÔNG đụng vào tài khoản LinkedIn của bạn.",
        "",
        "",
        "",
        "",
    ],
    ["", "", "", "", ""],
    ["📊 TỔNG QUAN PIPELINE HIỆN TẠI (Tự động cập nhật từ tab Leads)", "", "", "", ""],
    [
        "Tổng số Lead",
        "🆕 Mới (Chờ lọc)",
        "⭐ Ưu tiên HIGH (New)",
        "⏳ Chờ AI viết tin (Accepted)",
        "✉️ Sẵn sàng gửi (Ready)",
    ],
    [
        "=COUNTA(Leads!E2:E)",
        '=COUNTIF(Leads!B2:B,"New")',
        '=COUNTIFS(Leads!B2:B,"New",Leads!C2:C,"HIGH")',
        '=COUNTIF(Leads!B2:B,"Accepted")',
        '=COUNTIF(Leads!B2:B,"Ready to Message")',
    ],
    ["", "", "", "", ""],
    ["🚀 QUY TRÌNH 4 BƯỚC HÀNG NGÀY (Làm việc chính tại tab Leads)", "", "", "", ""],
    [
        "Bước",
        "Việc bạn cần làm",
        "Cột cần xem",
        "Đổi cột Status (B) thành",
        "Hệ thống tự làm tiếp",
    ],
    [
        "Bước 1\nLọc Lead ngon",
        "Mở tab Leads → bấm lọc Status = New (ưu tiên Priority = HIGH). Đọc nhanh góc tiếp cận để chọn khách phù hợp.",
        "E (Tên), F (LinkedIn), G (Chức vụ & Cty), I (Quick Angle)",
        "Skip (nếu không phù hợp)\nhoặc giữ nguyên New",
        "Bot tự tìm thêm lead mới lúc 06:30 & 13:30 hằng ngày (theo Config).",
    ],
    [
        "Bước 2\nGửi kết nối",
        "Mở link LinkedIn (cột F) để gửi lời mời kết nối. Nếu nick đang bị khóa reachout, vẫn cứ lọc sẵn Bước 1 cho tuần sau.",
        "F (LinkedIn URL), I (WGT Quick Angle)",
        "Connect Sent",
        "Lưu trạng thái để khỏi gửi trùng người đã reachout.",
    ],
    [
        "Bước 3\nKhách đồng ý",
        "Ngay khi thấy khách chấp nhận lời mời kết nối trên LinkedIn, quay lại Sheet đổi trạng thái dòng đó.",
        "E (Full Name), B (Status)",
        "Accepted\n(công tắc gọi AI)",
        "Bot quét hoạt động mới & tự soạn tin nhắn (mỗi 2 tiếng, hoặc bấm menu chạy ngay).",
    ],
    [
        "Bước 4\nGửi Follow-up",
        "Khi Status tự chuyển sang Ready to Message, copy tin ở cột J, chỉnh nhẹ cho tự nhiên rồi gửi trên LinkedIn.",
        "J (Suggested Follow-up), K (Latest Activity)",
        "Messaged",
        "Hoàn tất vòng đời lead; có thể theo dõi tổng quan ngay trên tab này.",
    ],
    ["", "", "", "", ""],
    ["🏷️ Ý NGHĨA 6 TRẠNG THÁI (STATUS) TRÊN TAB LEADS", "", "", "", ""],
    ["Status", "Ai cập nhật?", "Ý nghĩa", "Hành động tiếp theo", "Ghi chú"],
    [
        "New",
        "Bot tự gắn",
        "Lead mới được tìm thấy, chưa xử lý.",
        "Lọc xem phù hợp → gửi Connect hoặc chuyển Skip.",
        "Ưu tiên xử lý nhóm HIGH trước.",
    ],
    [
        "Connect Sent",
        "Sales",
        "Đã gửi lời mời kết nối trên LinkedIn.",
        "Chờ khách đồng ý rồi đổi sang Accepted.",
        "Đừng để sót bước đổi sang Accepted.",
    ],
    [
        "Accepted",
        "Sales",
        "Khách đã đồng ý kết nối — chờ AI soạn tin.",
        "Đợi bot chạy (mỗi 2h) hoặc bấm menu Soạn tin Follow-up.",
        "Chỉ các dòng có cột J trống mới được AI soạn.",
    ],
    [
        "Ready to Message",
        "Bot tự gắn",
        "AI đã soạn xong tin nhắn nháp ở cột J.",
        "Copy tin cột J, cá nhân hóa nhẹ rồi gửi khách.",
        "Đọc thêm cột K để nắm tin mới nhất của khách.",
    ],
    [
        "Messaged",
        "Sales",
        "Đã gửi tin nhắn follow-up cho khách.",
        "Chăm sóc hội thoại trực tiếp trên LinkedIn.",
        "Đã hoàn tất luồng tự động trong Sheet.",
    ],
    [
        "Skip",
        "Sales",
        "Lead không phù hợp / không muốn tiếp cận.",
        "Bỏ qua — không cần làm gì thêm.",
        "Giữ dòng lại để bot không tìm trùng lại.",
    ],
    ["", "", "", "", ""],
    ["💡 MẸO DÙNG NHANH & CÁC TAB PHỤ", "", "", "", ""],
    ["Mục", "Vị trí / Thao tác", "Công dụng", "Lưu ý quan trọng", "Tần suất dùng"],
    [
        "Mở rộng báo cáo sâu",
        "Tab Leads → bấm dấu (+) phía trên cột V",
        "Mở ra / thu gọn 10 cột phân tích chi tiết L → U (gồm tin nhắn đề xuất cột T).",
        "Mặc định thu gọn cho dễ nhìn trên laptop; chỉ mở khi cần đọc kỹ 1 lead.",
        "Khi soi lead kỹ",
    ],
    [
        "Chạy bot thủ công",
        "Menu 🤖 WGT LinkedIn trên thanh công cụ",
        "Bấm 'Soạn tin Follow-up' hoặc 'Tìm thêm Prospect mới ngay' (đợi 2–5 phút).",
        "Lần đầu bấm, Google hỏi cấp quyền 1 lần: Continue → Advanced → Go to ... → Allow.",
        "Khi cần chạy gấp",
    ],
    [
        "Tab Config",
        "Tab màu cam (Config)",
        "Chỉnh DAILY_LIMIT (số lead/ngày) và bật/tắt checkbox các dòng QUERY tìm kiếm.",
        "Không xóa tên cột hoặc đổi chữ DAILY_LIMIT / QUERY ở cột A.",
        "Hàng tuần",
    ],
    [
        "Tab Blacklist",
        "Tab màu đỏ (Blacklist)",
        "Dán link LinkedIn hoặc domain công ty đối thủ/khách cũ để bot tự loại bỏ.",
        "Chọn đúng cột Type: linkedin hoặc domain để lọc chính xác.",
        "Khi gặp đối thủ",
    ],
    [
        "Tab Logs",
        "Tab màu xám (Logs)",
        "Lịch sử chạy tự động & lỗi (nếu có) kèm link GitHub Actions.",
        "Chỉ cần mở kiểm tra nếu bấm nút menu mà đợi lâu chưa thấy dữ liệu.",
        "Khi cần kiểm tra lỗi",
    ],
]

LEADS_HEADER_NOTES: dict[int, str] = {
    1: "Trạng thái lead: New → Connect Sent → Accepted (bot sẽ tự soạn tin) → Ready to Message → Messaged / Skip.",
    2: "Mức độ ưu tiên do AI chấm: HIGH (nên ưu tiên trước), MEDIUM, LOW.",
    3: "Phân nhóm khách hàng: Client (thương hiệu eCommerce) hoặc Partner (Agency).",
    4: "Họ tên prospect (đã cố định cùng cột B–E để dễ cuộn ngang).",
    5: "Đường dẫn hồ sơ LinkedIn — bấm vào để mở trang cá nhân.",
    6: "Chức danh và tên công ty hiện tại.",
    7: "Thị trường mục tiêu: AU (Úc), US (Mỹ), CA (Canada).",
    8: "Gợi ý góc tiếp cận ngắn gọn nhất để gửi lời mời kết nối.",
    9: "Tin nhắn follow-up do AI tự viết sau khi bạn đổi Status sang Accepted.",
    10: "Tóm tắt hoạt động mới nhất của khách sau khi kết nối (hỗ trợ viết tin).",
    19: "Tin nhắn LinkedIn đề xuất dựa trên cột S: gọi đúng tên KH, ngắn gọn, đúng trọng tâm, tìm điểm kết nối tự nhiên, không sale, không agenda.",
    20: "Danh sách URL nguồn đã dùng để xác minh thông tin.",
    21: "Ngày giờ bot thêm lead vào bảng.",
}

CONFIG_HEADER_NOTES: dict[int, str] = {
    0: "Loại cấu hình: giữ nguyên DAILY_LIMIT hoặc QUERY.",
    1: "Số lead tối đa/ngày (với DAILY_LIMIT) hoặc từ khóa tìm kiếm (với QUERY).",
    2: "Tick để bật, bỏ tick để tạm tắt từ khóa.",
    3: "Thị trường mục tiêu: AU, US hoặc CA.",
    4: "Ghi chú ngắn để dễ quản lý nhóm khách.",
}

BLACKLIST_HEADER_NOTES: dict[int, str] = {
    0: "Dán link LinkedIn cá nhân hoặc tên miền công ty (ví dụ: example.com).",
    1: "Chọn 'linkedin' nếu là link hồ sơ, hoặc 'domain' nếu là website công ty.",
    2: "Lý do chặn (đối thủ, khách hàng cũ, người quen...).",
}

LOGS_HEADERS: list[str] = [
    "Timestamp",
    "Mode",
    "Status",
    "Trigger",
    "Provider & Model",
    "Processed",
    "Succeeded",
    "Failed",
    "Error Summary",
    "Run URL",
]

LEADS_HEADERS: list[str] = [
    "Lead ID",
    "Status",
    "Priority",
    "Segment",
    "Full Name",
    "LinkedIn URL",
    "Role & Company",
    "Market",
    "WGT Quick Angle",
    "Suggested Follow-up Message",
    "Latest Activity (Post-Accept)",
    "1. Profile Overview",
    "2. Company Intelligence",
    "3. Recent Activities",
    "4. Networking Opportunities",
    "5. Personal Relevance",
    "6. WGT Business Relevance",
    "7. Priority Assessment",
    "8. Recommended Approach",
    "9. Suggested LinkedIn Message",
    "11. Sources & Verification",
    "Created At",
]

STATUS_OPTIONS: list[str] = [
    "New",
    "Connect Sent",
    "Accepted",
    "Ready to Message",
    "Messaged",
    "Skip",
]

CONFIG_DEFAULT_ROWS: list[list[Any]] = [
    ["Key", "Value", "Enabled", "Market", "Notes"],
    ["DAILY_LIMIT", "100", True, "", "Số lượng prospect tối đa tìm mỗi ngày"],
    # AU (4 queries)
    [
        "QUERY",
        '"Head of eCommerce" Shopify Australia',
        True,
        "AU",
        "Client - eCommerce leader tại Úc",
    ],
    [
        "QUERY",
        '"Head of Digital" OR "Director of eCommerce" Sydney Shopify',
        True,
        "AU",
        "Client - Digital/eCommerce leader tại Sydney",
    ],
    [
        "QUERY",
        '"Founder" OR "CEO" eCommerce Melbourne Shopify',
        True,
        "AU",
        "Client - Founder/CEO eCommerce tại Melbourne",
    ],
    [
        "QUERY",
        '"Shopify Partner" OR "eCommerce Agency" Founder Australia',
        True,
        "AU",
        "Partner - Agency cần đối tác tech tại Úc",
    ],
    # US (9 queries)
    [
        "QUERY",
        '"Founder" OR "CEO" Shopify "United States"',
        True,
        "US",
        "Client - Founder/CEO thương hiệu eCommerce tại Mỹ",
    ],
    [
        "QUERY",
        '"Head of eCommerce" OR "VP of eCommerce" "Shopify Plus" US',
        True,
        "US",
        "Client - Lãnh đạo Shopify Plus tại Mỹ",
    ],
    [
        "QUERY",
        '"Director of eCommerce" California Shopify',
        True,
        "US",
        "Client - Director eCommerce tại California",
    ],
    [
        "QUERY",
        '"Head of Digital" OR "VP Digital" "New York" eCommerce',
        True,
        "US",
        "Client - VP/Head of Digital tại New York",
    ],
    [
        "QUERY",
        '"Founder" OR "CEO" DTC Texas Shopify',
        True,
        "US",
        "Client - Brand DTC tại Texas",
    ],
    [
        "QUERY",
        '"CTO" OR "Head of Engineering" eCommerce Shopify "United States"',
        True,
        "US",
        "Client - Tech leader eCommerce tại Mỹ",
    ],
    [
        "QUERY",
        '"Founder" OR "Head of eCommerce" beauty OR skincare Shopify US',
        True,
        "US",
        "Client - Ngành Beauty/Skincare tại Mỹ",
    ],
    [
        "QUERY",
        '"Founder" OR "Director of eCommerce" fashion OR apparel Shopify US',
        True,
        "US",
        "Client - Ngành Fashion/Apparel tại Mỹ",
    ],
    [
        "QUERY",
        '"Shopify Partner" OR "Digital Agency" Founder "United States"',
        True,
        "US",
        "Partner - Agency cần đối tác tech tại Mỹ",
    ],
    # CA (3 queries)
    [
        "QUERY",
        '"Director of eCommerce" Canada',
        True,
        "CA",
        "Client - Director eCommerce tại Canada",
    ],
    [
        "QUERY",
        '"Head of eCommerce" OR "Founder" Toronto Shopify',
        True,
        "CA",
        "Client - eCommerce leader tại Toronto",
    ],
    [
        "QUERY",
        '"VP of eCommerce" OR "CTO" Vancouver Shopify',
        True,
        "CA",
        "Client - eCommerce/Tech leader tại Vancouver",
    ],
]

BLACKLIST_HEADERS: list[str] = ["Value", "Type", "Reason"]


def load_service_account_info(sa_json_or_path: str) -> dict[str, Any]:
    """Load service account JSON from raw string, base64 string, or local file path."""
    raw = (sa_json_or_path or "").strip()
    if not raw:
        raise ValueError("GOOGLE_SA_JSON is empty")

    # 1. Raw JSON string
    if raw.startswith("{"):
        return json.loads(raw)

    # 2. Local file path
    candidate_path = Path(raw)
    if candidate_path.is_file():
        return json.loads(candidate_path.read_text(encoding="utf-8"))

    # 3. Base64-encoded JSON
    try:
        decoded = base64.b64decode(raw).decode("utf-8")
        if decoded.strip().startswith("{"):
            return json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError):
        pass

    raise ValueError(
        "GOOGLE_SA_JSON must be a valid JSON string, base64-encoded JSON, or existing file path."
    )


def report_to_row(lead_id: str, report: ProspectReport, created_at: str) -> list[str]:
    """Map a ProspectReport to the exact 22-column Leads row (A-V)."""
    return [
        lead_id,
        "New",
        report.priority,
        report.segment,
        report.full_name,
        report.linkedin_url,
        report.role_and_company,
        report.market,
        report.wgt_quick_angle,
        "",  # J: Suggested Follow-up Message (populated after Accepted)
        "",  # K: Latest Activity (Post-Accept)
        report.profile_overview,
        report.company_intelligence,
        report.recent_activities,
        report.networking_opportunities,
        report.personal_relevance,
        report.wgt_business_relevance,
        report.priority_assessment,
        report.recommended_approach,
        report.suggested_linkedin_message,
        "\n".join(report.sources_and_verification),
        created_at,
    ]


class SheetsClient:
    """Wrapper around gspread Spreadsheet operations for Leads, Config, and Blacklist."""

    def __init__(
        self,
        sheet_id: str,
        sa_json_or_path: str = "",
        spreadsheet: Any = None,
    ) -> None:
        self.sheet_id = sheet_id
        if spreadsheet is not None:
            self.spreadsheet = spreadsheet
        else:
            info = load_service_account_info(sa_json_or_path)
            gc = gspread.service_account_from_dict(info)
            self.spreadsheet = gc.open_by_key(sheet_id)

    def _get_or_create_worksheet(
        self, title: str, rows: int = 1000, cols: int = 25
    ) -> Any:
        try:
            return self.spreadsheet.worksheet(title)
        except WorksheetNotFound:
            return self.spreadsheet.add_worksheet(title=title, rows=rows, cols=cols)

    def init_sheet(self) -> None:
        """Idempotently initialize Hướng dẫn, Leads, Config, Blacklist, and Logs tabs."""
        guide_ws = self._get_or_create_worksheet(GUIDE_TAB, rows=45, cols=6)
        leads_ws = self._get_or_create_worksheet(LEADS_TAB, rows=1000, cols=23)
        config_ws = self._get_or_create_worksheet(CONFIG_TAB, rows=100, cols=6)
        blacklist_ws = self._get_or_create_worksheet(BLACKLIST_TAB, rows=500, cols=4)
        logs_ws = self._get_or_create_worksheet(
            LOGS_TAB, rows=1000, cols=len(LOGS_HEADERS)
        )

        # Always refresh the Guide tab content so formulas & instructions stay current
        guide_ws.clear()
        guide_ws.update(
            range_name=f"A1:E{len(GUIDE_ROWS)}",
            values=GUIDE_ROWS,
            value_input_option="USER_ENTERED",
        )

        # Ensure Leads headers (safely migrate legacy 21-col A:U layout -> 22-col A:V)
        first_row = leads_ws.row_values(1)
        if not first_row:
            leads_ws.update(
                range_name="A1:V1",
                values=[LEADS_HEADERS],
                value_input_option="RAW",
            )
        elif (
            len(first_row) >= 20
            and first_row[19].strip() == "11. Sources & Verification"
        ):
            self.spreadsheet.batch_update(
                {
                    "requests": [
                        {
                            "insertDimension": {
                                "range": {
                                    "sheetId": leads_ws.id,
                                    "dimension": "COLUMNS",
                                    "startIndex": 19,
                                    "endIndex": 20,
                                },
                                "inheritFromBefore": True,
                            }
                        }
                    ]
                }
            )
            leads_ws.update(
                range_name="A1:V1",
                values=[LEADS_HEADERS],
                value_input_option="RAW",
            )
        elif (
            len(first_row) >= 20
            and first_row[19].strip() == "9. Suggested LinkedIn Message"
        ):
            pass

        # Ensure Config defaults only if sheet is empty
        if not config_ws.get_all_values():
            config_ws.update(
                range_name=f"A1:E{len(CONFIG_DEFAULT_ROWS)}",
                values=CONFIG_DEFAULT_ROWS,
                value_input_option="RAW",
            )

        # Ensure Blacklist headers only if sheet is empty
        if not blacklist_ws.get_all_values():
            blacklist_ws.update(
                range_name="A1:C1",
                values=[BLACKLIST_HEADERS],
                value_input_option="RAW",
            )

        # Ensure Logs headers only if row 1 is empty
        if not logs_ws.row_values(1):
            logs_ws.update(
                range_name="A1:J1",
                values=[LOGS_HEADERS],
                value_input_option="RAW",
            )

        metadata = self.spreadsheet.fetch_sheet_metadata()
        sheet_meta_by_id: dict[int, dict[str, Any]] = {}
        for sh in metadata.get("sheets", []):
            props = sh.get("properties", {})
            if "sheetId" in props:
                sheet_meta_by_id[props["sheetId"]] = sh

        def _hex_rgb(hex_color: str) -> dict[str, float]:
            h = hex_color.lstrip("#")
            return {
                "red": round(int(h[0:2], 16) / 255.0, 4),
                "green": round(int(h[2:4], 16) / 255.0, 4),
                "blue": round(int(h[4:6], 16) / 255.0, 4),
            }

        def _grid_range(
            sheet_id: int, r0: int, r1: int, c0: int, c1: int
        ) -> dict[str, int]:
            return {
                "sheetId": sheet_id,
                "startRowIndex": r0,
                "endRowIndex": r1,
                "startColumnIndex": c0,
                "endColumnIndex": c1,
            }

        def _existing_cf_cols(meta: dict[str, Any]) -> set[int]:
            cols: set[int] = set()
            for cf in meta.get("conditionalFormats", []):
                if not isinstance(cf, dict):
                    continue
                for rng in cf.get("ranges", []):
                    if not isinstance(rng, dict):
                        continue
                    c0 = rng.get("startColumnIndex")
                    c1 = rng.get("endColumnIndex")
                    if isinstance(c0, int) and isinstance(c1, int) and c1 == c0 + 1:
                        cols.add(c0)
            return cols

        def _has_col_group(meta: dict[str, Any], start_idx: int, end_idx: int) -> bool:
            for grp in meta.get("columnGroups", []):
                if not isinstance(grp, dict):
                    continue
                rng = grp.get("range", {})
                if (
                    rng.get("startIndex") == start_idx
                    and rng.get("endIndex") == end_idx
                ):
                    return True
            return False

        def _append_header_notes(
            sheet_id: int, notes_by_col: dict[int, str]
        ) -> None:
            for col_idx, note_text in notes_by_col.items():
                requests_body.append(
                    {
                        "updateCells": {
                            "range": _grid_range(sheet_id, 0, 1, col_idx, col_idx + 1),
                            "rows": [{"values": [{"note": note_text}]}],
                            "fields": "note",
                        }
                    }
                )

        navy_dark = _hex_rgb("#0F172A")
        navy = _hex_rgb("#1E293B")
        teal = _hex_rgb("#0F766E")
        teal_soft = _hex_rgb("#F0FDFA")
        teal_text = _hex_rgb("#115E59")
        slate = _hex_rgb("#475569")
        section_bg = _hex_rgb("#E2E8F0")
        link_blue = _hex_rgb("#1D4ED8")
        white = _hex_rgb("#FFFFFF")
        stripe = _hex_rgb("#F8FAFC")
        text_dark = _hex_rgb("#0F172A")
        text_muted = _hex_rgb("#64748B")
        text_sources = _hex_rgb("#334155")
        border_soft = {"style": "SOLID", "color": _hex_rgb("#E2E8F0")}
        border_head = {"style": "SOLID_MEDIUM", "color": navy_dark}

        requests_body: list[dict[str, Any]] = [
            # Tab order, visibility, colors, and freeze panes
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": guide_ws.id,
                        "index": 0,
                        "hidden": False,
                        "tabColorStyle": {"rgbColor": teal},
                        "gridProperties": {
                            "hideGridlines": True,
                            "frozenRowCount": 0,
                        },
                    },
                    "fields": "index,hidden,tabColorStyle,gridProperties.hideGridlines,gridProperties.frozenRowCount",
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": leads_ws.id,
                        "index": 1,
                        "tabColorStyle": {"rgbColor": _hex_rgb("#2563EB")},
                        "gridProperties": {
                            "frozenRowCount": 1,
                            "frozenColumnCount": 5,
                        },
                    },
                    "fields": "index,tabColorStyle,gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": config_ws.id,
                        "index": 2,
                        "tabColorStyle": {"rgbColor": _hex_rgb("#D97706")},
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "index,tabColorStyle,gridProperties.frozenRowCount",
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": blacklist_ws.id,
                        "index": 3,
                        "tabColorStyle": {"rgbColor": _hex_rgb("#DC2626")},
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "index,tabColorStyle,gridProperties.frozenRowCount",
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": logs_ws.id,
                        "index": 4,
                        "hidden": False,
                        "tabColorStyle": {"rgbColor": text_muted},
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "index,hidden,tabColorStyle,gridProperties.frozenRowCount",
                }
            },
            # Status dropdown on Leads!B2:B1000
            {
                "setDataValidation": {
                    "range": _grid_range(leads_ws.id, 1, 1000, 1, 2),
                    "rule": {
                        "condition": {
                            "type": "ONE_OF_LIST",
                            "values": [
                                {"userEnteredValue": opt} for opt in STATUS_OPTIONS
                            ],
                        },
                        "showCustomUi": True,
                        "strict": False,
                    },
                }
            },
            # Enabled checkbox validation on Config!C2:C100
            {
                "setDataValidation": {
                    "range": _grid_range(config_ws.id, 1, 100, 2, 3),
                    "rule": {
                        "condition": {"type": "BOOLEAN"},
                        "showCustomUi": True,
                        "strict": False,
                    },
                }
            },
            # Market dropdown on Config!D2:D100
            {
                "setDataValidation": {
                    "range": _grid_range(config_ws.id, 1, 100, 3, 4),
                    "rule": {
                        "condition": {
                            "type": "ONE_OF_LIST",
                            "values": [
                                {"userEnteredValue": opt}
                                for opt in ("AU", "US", "CA")
                            ],
                        },
                        "showCustomUi": True,
                        "strict": False,
                    },
                }
            },
            # Type dropdown on Blacklist!B2:B500
            {
                "setDataValidation": {
                    "range": _grid_range(blacklist_ws.id, 1, 500, 1, 2),
                    "rule": {
                        "condition": {
                            "type": "ONE_OF_LIST",
                            "values": [
                                {"userEnteredValue": opt}
                                for opt in ("linkedin", "domain")
                            ],
                        },
                        "showCustomUi": True,
                        "strict": False,
                    },
                }
            },
        ]

        # Alternating row striping (only if sheet has no bandedRanges yet)
        for ws, r_end, c_end in [
            (leads_ws, 1000, len(LEADS_HEADERS)),
            (config_ws, 100, 5),
            (blacklist_ws, 500, len(BLACKLIST_HEADERS)),
            (logs_ws, 1000, len(LOGS_HEADERS)),
        ]:
            if not sheet_meta_by_id.get(ws.id, {}).get("bandedRanges"):
                requests_body.append(
                    {
                        "addBanding": {
                            "bandedRange": {
                                "range": _grid_range(ws.id, 0, r_end, 0, c_end),
                                "rowProperties": {
                                    "headerColor": navy,
                                    "firstBandColor": white,
                                    "secondBandColor": stripe,
                                },
                            }
                        }
                    }
                )

        # Header styling (dark slate-navy, white bold Roboto 10pt, 42px height)
        for ws, c_end in [
            (leads_ws, len(LEADS_HEADERS)),
            (config_ws, 5),
            (blacklist_ws, len(BLACKLIST_HEADERS)),
            (logs_ws, len(LOGS_HEADERS)),
        ]:
            requests_body.extend(
                [
                    {
                        "repeatCell": {
                            "range": _grid_range(ws.id, 0, 1, 0, c_end),
                            "cell": {
                                "userEnteredFormat": {
                                    "backgroundColor": navy,
                                    "horizontalAlignment": "CENTER",
                                    "verticalAlignment": "MIDDLE",
                                    "wrapStrategy": "WRAP",
                                    "padding": {
                                        "top": 6,
                                        "bottom": 6,
                                        "left": 8,
                                        "right": 8,
                                    },
                                    "textFormat": {
                                        "fontFamily": "Roboto",
                                        "fontSize": 10,
                                        "bold": True,
                                        "foregroundColor": white,
                                    },
                                }
                            },
                            "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,wrapStrategy,padding,textFormat)",
                        }
                    },
                    {
                        "updateDimensionProperties": {
                            "range": {
                                "sheetId": ws.id,
                                "dimension": "ROWS",
                                "startIndex": 0,
                                "endIndex": 1,
                            },
                            "properties": {"pixelSize": 42},
                            "fields": "pixelSize",
                        }
                    },
                ]
            )

        # Section-color Leads header row: I:K (Action Zone = teal), L:U (Deep-Dive = slate)
        requests_body.extend(
            [
                {
                    "repeatCell": {
                        "range": _grid_range(leads_ws.id, 0, 1, 8, 11),
                        "cell": {
                            "userEnteredFormat": {"backgroundColor": teal}
                        },
                        "fields": "userEnteredFormat.backgroundColor",
                    }
                },
                {
                    "repeatCell": {
                        "range": _grid_range(leads_ws.id, 0, 1, 11, 21),
                        "cell": {
                            "userEnteredFormat": {"backgroundColor": slate}
                        },
                        "fields": "userEnteredFormat.backgroundColor",
                    }
                },
            ]
        )

        # Body defaults & soft grid borders
        for ws, r_end, border_r_end, c_end in [
            (leads_ws, 1000, 100, len(LEADS_HEADERS)),
            (config_ws, 100, 30, 5),
            (blacklist_ws, 500, 50, len(BLACKLIST_HEADERS)),
            (logs_ws, 1000, 100, len(LOGS_HEADERS)),
        ]:
            requests_body.extend(
                [
                    {
                        "repeatCell": {
                            "range": _grid_range(ws.id, 1, r_end, 0, c_end),
                            "cell": {
                                "userEnteredFormat": {
                                    "horizontalAlignment": "LEFT",
                                    "verticalAlignment": "TOP",
                                    "wrapStrategy": "WRAP",
                                    "padding": {
                                        "top": 6,
                                        "bottom": 6,
                                        "left": 8,
                                        "right": 8,
                                    },
                                    "textFormat": {
                                        "fontFamily": "Roboto",
                                        "fontSize": 10,
                                        "bold": False,
                                        "foregroundColor": text_dark,
                                    },
                                }
                            },
                            "fields": "userEnteredFormat(horizontalAlignment,verticalAlignment,wrapStrategy,padding,textFormat)",
                        }
                    },
                    {
                        "updateBorders": {
                            "range": _grid_range(ws.id, 0, border_r_end, 0, c_end),
                            "top": border_soft,
                            "bottom": border_soft,
                            "left": border_soft,
                            "right": border_soft,
                            "innerHorizontal": border_soft,
                            "innerVertical": border_soft,
                        }
                    },
                    {
                        "updateBorders": {
                            "range": _grid_range(ws.id, 0, 1, 0, c_end),
                            "bottom": border_head,
                        }
                    },
                ]
            )

        # Column refinements on Leads
        requests_body.extend(
            [
                {
                    "repeatCell": {
                        "range": _grid_range(leads_ws.id, 1, 1000, 0, 1),
                        "cell": {
                            "userEnteredFormat": {
                                "horizontalAlignment": "CENTER",
                                "wrapStrategy": "CLIP",
                                "textFormat": {
                                    "fontFamily": "Roboto Mono",
                                    "fontSize": 9,
                                    "foregroundColor": text_muted,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(horizontalAlignment,wrapStrategy,textFormat)",
                    }
                },
                {
                    "repeatCell": {
                        "range": _grid_range(leads_ws.id, 1, 1000, 4, 5),
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 10,
                                    "bold": True,
                                    "foregroundColor": text_dark,
                                }
                            }
                        },
                        "fields": "userEnteredFormat.textFormat",
                    }
                },
                {
                    "repeatCell": {
                        "range": _grid_range(leads_ws.id, 1, 1000, 5, 6),
                        "cell": {
                            "userEnteredFormat": {
                                "wrapStrategy": "CLIP",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 9,
                                    "foregroundColor": link_blue,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(wrapStrategy,textFormat)",
                    }
                },
                # Deep-dive report columns L:U use CLIP to prevent bloated row heights
                {
                    "repeatCell": {
                        "range": _grid_range(leads_ws.id, 1, 1000, 11, 21),
                        "cell": {
                            "userEnteredFormat": {
                                "wrapStrategy": "CLIP",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 9,
                                    "foregroundColor": text_sources,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(wrapStrategy,textFormat)",
                    }
                },
                # Hide Lead ID (Col A) from Sales view while keeping it for deduplication
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": leads_ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": 0,
                            "endIndex": 1,
                        },
                        "properties": {"hiddenByUser": True},
                        "fields": "hiddenByUser",
                    }
                },
            ]
        )

        # Group and collapse deep-dive columns L:U (11..21) with a '+' button above Col V
        leads_meta = sheet_meta_by_id.get(leads_ws.id, {})
        if _has_col_group(leads_meta, 11, 20) and not _has_col_group(
            leads_meta, 11, 21
        ):
            requests_body.append(
                {
                    "deleteDimensionGroup": {
                        "range": {
                            "sheetId": leads_ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": 11,
                            "endIndex": 20,
                        }
                    }
                }
            )
        if not _has_col_group(leads_meta, 11, 21):
            requests_body.append(
                {
                    "addDimensionGroup": {
                        "range": {
                            "sheetId": leads_ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": 11,
                            "endIndex": 21,
                        }
                    }
                }
            )
        requests_body.extend(
            [
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": leads_ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": 11,
                            "endIndex": 21,
                        },
                        "properties": {"hiddenByUser": True},
                        "fields": "hiddenByUser",
                    }
                },
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": leads_ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": 21,
                            "endIndex": 22,
                        },
                        "properties": {"hiddenByUser": False},
                        "fields": "hiddenByUser",
                    }
                },
            ]
        )

        # Compact previously stretched Leads data rows
        raw_row_count = (
            leads_meta.get("properties", {})
            .get("gridProperties", {})
            .get("rowCount")
        )
        resize_end = (
            min(raw_row_count, 200)
            if isinstance(raw_row_count, int) and raw_row_count > 1
            else 100
        )
        requests_body.append(
            {
                "autoResizeDimensions": {
                    "dimensions": {
                        "sheetId": leads_ws.id,
                        "dimension": "ROWS",
                        "startIndex": 1,
                        "endIndex": resize_end,
                    }
                }
            }
        )

        for col_idx in (1, 2, 3, 7, 21):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(
                            leads_ws.id, 1, 1000, col_idx, col_idx + 1
                        ),
                        "cell": {
                            "userEnteredFormat": {"horizontalAlignment": "CENTER"}
                        },
                        "fields": "userEnteredFormat.horizontalAlignment",
                    }
                }
            )

        # Column refinements on Config, Blacklist, and Logs
        requests_body.append(
            {
                "repeatCell": {
                    "range": _grid_range(config_ws.id, 1, 100, 0, 1),
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {
                                "fontFamily": "Roboto",
                                "fontSize": 10,
                                "bold": True,
                                "foregroundColor": text_dark,
                            }
                        }
                    },
                    "fields": "userEnteredFormat.textFormat",
                }
            }
        )
        for col_idx in (2, 3):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(
                            config_ws.id, 1, 100, col_idx, col_idx + 1
                        ),
                        "cell": {
                            "userEnteredFormat": {"horizontalAlignment": "CENTER"}
                        },
                        "fields": "userEnteredFormat.horizontalAlignment",
                    }
                }
            )
        requests_body.append(
            {
                "repeatCell": {
                    "range": _grid_range(blacklist_ws.id, 1, 500, 1, 2),
                    "cell": {
                        "userEnteredFormat": {"horizontalAlignment": "CENTER"}
                    },
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            }
        )
        for col_idx in (1, 2, 3, 5, 6, 7):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(
                            logs_ws.id, 1, 1000, col_idx, col_idx + 1
                        ),
                        "cell": {
                            "userEnteredFormat": {"horizontalAlignment": "CENTER"}
                        },
                        "fields": "userEnteredFormat.horizontalAlignment",
                    }
                }
            )
        requests_body.append(
            {
                "repeatCell": {
                    "range": _grid_range(logs_ws.id, 1, 1000, 9, 10),
                    "cell": {
                        "userEnteredFormat": {
                            "wrapStrategy": "CLIP",
                            "textFormat": {
                                "fontFamily": "Roboto",
                                "fontSize": 9,
                                "foregroundColor": text_sources,
                            },
                        }
                    },
                    "fields": "userEnteredFormat(wrapStrategy,textFormat)",
                }
            }
        )

        # Balanced column widths (px) tuned for laptop screens
        col_widths_by_sheet = {
            guide_ws.id: [155, 220, 185, 230, 250],
            leads_ws.id: [
                110, 136, 80, 96, 155, 155, 195, 64, 290, 340, 240,
                280, 280, 250, 260, 240, 260, 260, 260, 340, 230, 130,
            ],
            config_ws.id: [130, 420, 90, 90, 340],
            blacklist_ws.id: [340, 110, 320],
            logs_ws.id: [165, 105, 110, 145, 230, 95, 95, 85, 360, 300],
        }
        for sheet_id, widths in col_widths_by_sheet.items():
            for col_idx, px in enumerate(widths):
                requests_body.append(
                    {
                        "updateDimensionProperties": {
                            "range": {
                                "sheetId": sheet_id,
                                "dimension": "COLUMNS",
                                "startIndex": col_idx,
                                "endIndex": col_idx + 1,
                            },
                            "properties": {"pixelSize": px},
                            "fields": "pixelSize",
                        }
                    }
                )

        # Vietnamese header tooltip notes
        _append_header_notes(leads_ws.id, LEADS_HEADER_NOTES)
        _append_header_notes(config_ws.id, CONFIG_HEADER_NOTES)
        _append_header_notes(blacklist_ws.id, BLACKLIST_HEADER_NOTES)

        # Basic filters on Leads & Logs
        requests_body.extend(
            [
                {
                    "setBasicFilter": {
                        "filter": {
                            "range": _grid_range(
                                leads_ws.id, 0, 1000, 0, len(LEADS_HEADERS)
                            )
                        }
                    }
                },
                {
                    "setBasicFilter": {
                        "filter": {
                            "range": _grid_range(
                                logs_ws.id, 0, 1000, 0, len(LOGS_HEADERS)
                            )
                        }
                    }
                },
            ]
        )

        # High-contrast conditional formatting badges (per-column idempotent)
        def _add_badge_rules(
            sheet_id: int,
            col_idx: int,
            specs: list[tuple[str, str, str, bool]],
        ) -> None:
            for label, bg_hex, fg_hex, bold in reversed(specs):
                requests_body.append(
                    {
                        "addConditionalFormatRule": {
                            "index": 0,
                            "rule": {
                                "ranges": [
                                    _grid_range(
                                        sheet_id, 1, 1000, col_idx, col_idx + 1
                                    )
                                ],
                                "booleanRule": {
                                    "condition": {
                                        "type": "TEXT_EQ",
                                        "values": [{"userEnteredValue": label}],
                                    },
                                    "format": {
                                        "backgroundColor": _hex_rgb(bg_hex),
                                        "textFormat": {
                                            "foregroundColor": _hex_rgb(fg_hex),
                                            "bold": bold,
                                        },
                                    },
                                },
                            },
                        }
                    }
                )

        existing_leads_cf_cols = _existing_cf_cols(leads_meta)
        if 2 not in existing_leads_cf_cols:
            _add_badge_rules(
                leads_ws.id,
                2,
                [
                    ("HIGH", "#DCFCE7", "#166534", True),
                    ("MEDIUM", "#FEF3C7", "#92400E", True),
                    ("LOW", "#F1F5F9", "#475569", True),
                ],
            )
        if 1 not in existing_leads_cf_cols:
            _add_badge_rules(
                leads_ws.id,
                1,
                [
                    ("New", "#E0F2FE", "#075985", True),
                    ("Connect Sent", "#E0E7FF", "#3730A3", False),
                    ("Accepted", "#FEF3C7", "#92400E", True),
                    ("Ready to Message", "#DCFCE7", "#166534", True),
                    ("Messaged", "#F3E8FF", "#6B21A8", False),
                    ("Skip", "#F1F5F9", "#64748B", False),
                ],
            )
        if 3 not in existing_leads_cf_cols:
            _add_badge_rules(
                leads_ws.id,
                3,
                [
                    ("Client", "#EFF6FF", "#1D4ED8", True),
                    ("Partner", "#ECFDF5", "#047857", True),
                ],
            )

        existing_logs_cf_cols = _existing_cf_cols(
            sheet_meta_by_id.get(logs_ws.id, {})
        )
        if 2 not in existing_logs_cf_cols:
            _add_badge_rules(
                logs_ws.id,
                2,
                [
                    ("SUCCESS", "#DCFCE7", "#166534", True),
                    ("PARTIAL", "#FEF3C7", "#92400E", True),
                    ("FAILED", "#FEE2E2", "#991B1B", True),
                    ("NO_WORK", "#F1F5F9", "#475569", False),
                ],
            )

        # Styling for Hướng dẫn tab (unmerge first for idempotency)
        requests_body.append(
            {"unmergeCells": {"range": _grid_range(guide_ws.id, 0, 45, 0, 5)}}
        )
        for row_idx in (0, 1, 3, 7, 14, 23):
            requests_body.append(
                {
                    "mergeCells": {
                        "range": _grid_range(guide_ws.id, row_idx, row_idx + 1, 0, 5),
                        "mergeType": "MERGE_ALL",
                    }
                }
            )

        # Base styling on Guide tab
        requests_body.extend(
            [
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, 0, len(GUIDE_ROWS), 0, 5),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": white,
                                "horizontalAlignment": "LEFT",
                                "verticalAlignment": "MIDDLE",
                                "wrapStrategy": "WRAP",
                                "padding": {
                                    "top": 6,
                                    "bottom": 6,
                                    "left": 10,
                                    "right": 10,
                                },
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 10,
                                    "bold": False,
                                    "foregroundColor": text_dark,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,wrapStrategy,padding,textFormat)",
                    }
                },
                # Hero banner (row 0)
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, 0, 1, 0, 5),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": navy_dark,
                                "horizontalAlignment": "LEFT",
                                "verticalAlignment": "MIDDLE",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 13,
                                    "bold": True,
                                    "foregroundColor": white,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,textFormat)",
                    }
                },
                # Subtitle safety note (row 1)
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, 1, 2, 0, 5),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": teal_soft,
                                "horizontalAlignment": "LEFT",
                                "verticalAlignment": "MIDDLE",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 10,
                                    "italic": True,
                                    "foregroundColor": teal_text,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,textFormat)",
                    }
                },
            ]
        )

        # Section headers (rows 3, 7, 14, 23)
        for sec_row in (3, 7, 14, 23):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, sec_row, sec_row + 1, 0, 5),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": section_bg,
                                "horizontalAlignment": "LEFT",
                                "verticalAlignment": "MIDDLE",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 10,
                                    "bold": True,
                                    "foregroundColor": navy_dark,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,textFormat)",
                    }
                }
            )

        # Table headers (rows 8, 15, 24)
        for th_row in (8, 15, 24):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, th_row, th_row + 1, 0, 5),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": navy,
                                "horizontalAlignment": "CENTER",
                                "verticalAlignment": "MIDDLE",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 10,
                                    "bold": True,
                                    "foregroundColor": white,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,textFormat)",
                    }
                }
            )

        # KPI labels (row 4) & KPI live values (row 5)
        requests_body.append(
            {
                "repeatCell": {
                    "range": _grid_range(guide_ws.id, 4, 5, 0, 5),
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": stripe,
                            "horizontalAlignment": "CENTER",
                            "verticalAlignment": "MIDDLE",
                            "textFormat": {
                                "fontFamily": "Roboto",
                                "fontSize": 9,
                                "bold": True,
                                "foregroundColor": slate,
                            },
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,textFormat)",
                }
            }
        )
        kpi_accents = [
            ("#F1F5F9", "#0F172A"),
            ("#E0F2FE", "#075985"),
            ("#DCFCE7", "#166534"),
            ("#FEF3C7", "#92400E"),
            ("#D1FAE5", "#065F46"),
        ]
        for col_idx, (bg_hex, fg_hex) in enumerate(kpi_accents):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, 5, 6, col_idx, col_idx + 1),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": _hex_rgb(bg_hex),
                                "horizontalAlignment": "CENTER",
                                "verticalAlignment": "MIDDLE",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 18,
                                    "bold": True,
                                    "foregroundColor": _hex_rgb(fg_hex),
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,textFormat)",
                    }
                }
            )

        # Bold Step / Tip labels in col A of Workflow & Tips tables
        for r0, r1 in ((9, 13), (25, 30)):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, r0, r1, 0, 1),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": stripe,
                                "horizontalAlignment": "CENTER",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 10,
                                    "bold": True,
                                    "foregroundColor": navy,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,textFormat)",
                    }
                }
            )

        # Status badge colors on Guide A17:A22 matching Leads
        guide_status_colors = [
            ("#E0F2FE", "#075985"),  # New
            ("#E0E7FF", "#3730A3"),  # Connect Sent
            ("#FEF3C7", "#92400E"),  # Accepted
            ("#DCFCE7", "#166534"),  # Ready to Message
            ("#F3E8FF", "#6B21A8"),  # Messaged
            ("#F1F5F9", "#64748B"),  # Skip
        ]
        for offset, (bg_hex, fg_hex) in enumerate(guide_status_colors):
            r_idx = 16 + offset
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, r_idx, r_idx + 1, 0, 1),
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": _hex_rgb(bg_hex),
                                "horizontalAlignment": "CENTER",
                                "textFormat": {
                                    "fontFamily": "Roboto",
                                    "fontSize": 10,
                                    "bold": True,
                                    "foregroundColor": _hex_rgb(fg_hex),
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,textFormat)",
                    }
                }
            )

        # Center "Ai cập nhật?" (B17:B22) and "Tần suất dùng" (E26:E30)
        for r0, r1, c0, c1 in ((16, 22, 1, 2), (25, 30, 4, 5)):
            requests_body.append(
                {
                    "repeatCell": {
                        "range": _grid_range(guide_ws.id, r0, r1, c0, c1),
                        "cell": {
                            "userEnteredFormat": {"horizontalAlignment": "CENTER"}
                        },
                        "fields": "userEnteredFormat.horizontalAlignment",
                    }
                }
            )

        # Soft borders around each table block on Guide tab
        for r0, r1 in ((4, 6), (8, 13), (15, 22), (24, 30)):
            requests_body.append(
                {
                    "updateBorders": {
                        "range": _grid_range(guide_ws.id, r0, r1, 0, 5),
                        "top": border_soft,
                        "bottom": border_soft,
                        "left": border_soft,
                        "right": border_soft,
                        "innerHorizontal": border_soft,
                        "innerVertical": border_soft,
                    }
                }
            )

        # Comfortable row heights on Guide tab
        guide_row_heights = [
            (0, 1, 46),
            (1, 2, 34),
            (2, 3, 12),
            (3, 4, 30),
            (4, 5, 32),
            (5, 6, 44),
            (6, 7, 12),
            (7, 8, 30),
            (8, 9, 34),
            (9, 13, 58),
            (13, 14, 12),
            (14, 15, 30),
            (15, 16, 32),
            (16, 22, 42),
            (22, 23, 12),
            (23, 24, 30),
            (24, 25, 32),
            (25, 30, 52),
        ]
        for r0, r1, px in guide_row_heights:
            requests_body.append(
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": guide_ws.id,
                            "dimension": "ROWS",
                            "startIndex": r0,
                            "endIndex": r1,
                        },
                        "properties": {"pixelSize": px},
                        "fields": "pixelSize",
                    }
                }
            )

        self.spreadsheet.batch_update({"requests": requests_body})

    def get_config(self) -> tuple[int, list[dict[str, str]]]:
        """Read DAILY_LIMIT and enabled queries from Config tab."""
        ws = self.spreadsheet.worksheet(CONFIG_TAB)
        rows = ws.get_all_values()
        daily_limit = 25
        queries: list[dict[str, str]] = []

        for row in rows[1:]:
            if not row:
                continue
            key = (row[0] if len(row) > 0 else "").strip().upper()
            value = (row[1] if len(row) > 1 else "").strip()
            enabled_raw = (row[2] if len(row) > 2 else "TRUE").strip().lower()
            market = (row[3] if len(row) > 3 else "").strip().upper()

            if key == "DAILY_LIMIT" and value:
                try:
                    daily_limit = max(1, int(value))
                except ValueError:
                    logger.warning(
                        "Invalid DAILY_LIMIT value %r in Config; using default 25", value
                    )
            elif key == "QUERY" and value:
                is_enabled = enabled_raw not in {"false", "0", "no", "off"}
                if is_enabled:
                    queries.append({"query": value, "market": market})

        return daily_limit, queries

    def get_blacklist(self) -> tuple[set[str], set[str]]:
        """Read blacklisted LinkedIn URLs and company domains from Blacklist tab."""
        ws = self.spreadsheet.worksheet(BLACKLIST_TAB)
        rows = ws.get_all_values()
        urls: set[str] = set()
        domains: set[str] = set()

        for row in rows[1:]:
            if not row:
                continue
            raw_value = (row[0] if len(row) > 0 else "").strip()
            entry_type = (row[1] if len(row) > 1 else "").strip().lower()
            if not raw_value:
                continue

            if entry_type == "linkedin" or "linkedin.com/in/" in raw_value.lower():
                norm_url = normalize_linkedin_url(raw_value)
                if norm_url:
                    urls.add(norm_url)
            else:
                domain = extract_domain(raw_value)
                if domain:
                    domains.add(domain)

        return urls, domains

    def get_existing_lead_ids(self) -> set[str]:
        """Return existing Lead IDs from Leads col A plus hashed col F URLs."""
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        rows = ws.get_all_values()
        existing: set[str] = set()

        for row in rows[1:]:
            if len(row) > 0 and row[0].strip():
                existing.add(row[0].strip())
            if len(row) > 5 and row[5].strip():
                norm = normalize_linkedin_url(row[5].strip())
                if norm:
                    existing.add(compute_lead_id(norm))

        return existing

    def append_lead(
        self, lead_id: str, report: ProspectReport, created_at: str
    ) -> None:
        """Append a single ProspectReport row using RAW input option."""
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        row = report_to_row(lead_id, report, created_at)
        ws.append_row(row, value_input_option="RAW")

    def append_leads_batch(
        self, items: list[tuple[str, ProspectReport, str]]
    ) -> None:
        """Append multiple ProspectReport rows in one Sheets API call using RAW input."""
        if not items:
            return
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        rows = [
            report_to_row(lead_id, report, created_at)
            for lead_id, report, created_at in items
        ]
        ws.append_rows(rows, value_input_option="RAW")

    def sync_config(self, target_daily_limit: int = 100) -> dict[str, int]:
        """Non-destructively update DAILY_LIMIT and append missing starter QUERY rows."""
        ws = self._get_or_create_worksheet(CONFIG_TAB, rows=100, cols=6)
        existing_rows = ws.get_all_values()

        if not existing_rows:
            rows_to_write = [list(r) for r in CONFIG_DEFAULT_ROWS]
            rows_to_write[1][1] = str(target_daily_limit)
            ws.update(
                range_name=f"A1:E{len(rows_to_write)}",
                values=rows_to_write,
                value_input_option="RAW",
            )
            self.spreadsheet.batch_update(
                {
                    "requests": [
                        {
                            "setDataValidation": {
                                "range": {
                                    "sheetId": ws.id,
                                    "startRowIndex": 1,
                                    "endRowIndex": 100,
                                    "startColumnIndex": 2,
                                    "endColumnIndex": 3,
                                },
                                "rule": {
                                    "condition": {"type": "BOOLEAN"},
                                    "showCustomUi": True,
                                    "strict": False,
                                },
                            }
                        }
                    ]
                }
            )
            return {
                "updated_limit": target_daily_limit,
                "added_queries": len(rows_to_write) - 2,
            }

        limit_row_num: int | None = None
        existing_queries: set[str] = set()
        for row_num, row in enumerate(existing_rows[1:], start=2):
            if not row:
                continue
            key = (row[0] if len(row) > 0 else "").strip().upper()
            value = (row[1] if len(row) > 1 else "").strip()
            if key == "DAILY_LIMIT" and limit_row_num is None:
                limit_row_num = row_num
            elif key == "QUERY" and value:
                existing_queries.add(value.lower())

        if limit_row_num is not None:
            ws.update(
                range_name=f"B{limit_row_num}",
                values=[[str(target_daily_limit)]],
                value_input_option="RAW",
            )
        else:
            ws.append_row(
                [
                    "DAILY_LIMIT",
                    str(target_daily_limit),
                    True,
                    "",
                    "Số lượng prospect tối đa tìm mỗi ngày",
                ],
                value_input_option="RAW",
            )

        missing_rows: list[list[Any]] = []
        for row in CONFIG_DEFAULT_ROWS[2:]:
            q_text = str(row[1]).strip()
            if q_text.lower() not in existing_queries:
                missing_rows.append(list(row))

        if missing_rows:
            ws.append_rows(missing_rows, value_input_option="RAW")

        self.spreadsheet.batch_update(
            {
                "requests": [
                    {
                        "setDataValidation": {
                            "range": {
                                "sheetId": ws.id,
                                "startRowIndex": 1,
                                "endRowIndex": 100,
                                "startColumnIndex": 2,
                                "endColumnIndex": 3,
                            },
                            "rule": {
                                "condition": {"type": "BOOLEAN"},
                                "showCustomUi": True,
                                "strict": False,
                            },
                        }
                    }
                ]
            }
        )

        return {
            "updated_limit": target_daily_limit,
            "added_queries": len(missing_rows),
        }

    def get_accepted_leads_for_followup(self) -> list[dict[str, Any]]:
        """Return Leads rows with Status=='Accepted' and blank Col J."""
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        rows = ws.get_all_values()
        results: list[dict[str, Any]] = []

        for row_number, row in enumerate(rows[1:], start=2):
            padded = row + [""] * max(0, len(LEADS_HEADERS) - len(row))
            status = padded[1].strip().lower()
            followup_msg = padded[9].strip()

            if status == "accepted" and not followup_msg:
                record = {
                    header: padded[idx] for idx, header in enumerate(LEADS_HEADERS)
                }
                record["row_number"] = row_number
                results.append(record)

        return results

    def update_followup_row(self, row_number: int, draft: FollowUpDraft) -> None:
        """Update Status (B), Suggested Follow-up Message (J), and Latest Activity (K)."""
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        ws.batch_update(
            [
                {"range": f"B{row_number}", "values": [["Ready to Message"]]},
                {"range": f"J{row_number}", "values": [[draft.suggested_message]]},
                {
                    "range": f"K{row_number}",
                    "values": [[draft.latest_activity_summary]],
                },
            ],
            value_input_option="RAW",
        )

    def get_leads_missing_suggested_message(self) -> list[dict[str, Any]]:
        """Return Leads rows with non-empty Col S (Recommended Approach) and blank Col T."""
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        rows = ws.get_all_values()
        results: list[dict[str, Any]] = []

        for row_number, row in enumerate(rows[1:], start=2):
            padded = row + [""] * max(0, len(LEADS_HEADERS) - len(row))
            recommended = padded[18].strip()
            suggested_msg = padded[19].strip()

            if recommended and not suggested_msg:
                record = {
                    header: padded[idx] for idx, header in enumerate(LEADS_HEADERS)
                }
                record["row_number"] = row_number
                results.append(record)

        return results

    def update_suggested_message_cell(self, row_number: int, message: str) -> None:
        """Update Column T (9. Suggested LinkedIn Message) for a single Leads row."""
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        ws.update(
            range_name=f"T{row_number}",
            values=[[message]],
            value_input_option="RAW",
        )

    def fix_linkedin_urls(self, dry_run: bool = False) -> dict[str, int]:
        """Re-normalize LinkedIn URLs in Col F and Col U across existing Leads rows."""
        ws = self.spreadsheet.worksheet(LEADS_TAB)
        rows = ws.get_all_values()

        scanned = 0
        fixed_rows = 0
        invalid_urls = 0
        updates: list[dict[str, Any]] = []

        for row_number, row in enumerate(rows[1:], start=2):
            padded = row + [""] * max(0, len(LEADS_HEADERS) - len(row))
            raw_url = padded[5].strip()
            raw_sources = padded[20]
            if not raw_url and not raw_sources.strip():
                continue

            scanned += 1
            row_changed = False

            if raw_url:
                norm_url = normalize_linkedin_url(raw_url)
                if norm_url is None:
                    invalid_urls += 1
                    logger.warning(
                        "Row %d has invalid LinkedIn URL: %r", row_number, raw_url
                    )
                elif norm_url != raw_url:
                    updates.append({"range": f"F{row_number}", "values": [[norm_url]]})
                    row_changed = True

            if raw_sources.strip():
                source_lines = raw_sources.splitlines()
                new_lines = [
                    (normalize_linkedin_url(line) or line)
                    if "linkedin.com/in/" in line.lower()
                    else line
                    for line in source_lines
                ]
                new_sources = "\n".join(new_lines)
                if new_sources != raw_sources:
                    updates.append(
                        {"range": f"U{row_number}", "values": [[new_sources]]}
                    )
                    row_changed = True

            if row_changed:
                fixed_rows += 1

        if not dry_run and updates:
            for i in range(0, len(updates), 200):
                ws.batch_update(updates[i : i + 200], value_input_option="RAW")

        return {
            "scanned": scanned,
            "fixed_rows": fixed_rows,
            "updated_cells": len(updates),
            "invalid_urls": invalid_urls,
        }

    def append_run_log(
        self,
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
        """Append an execution summary row to the Logs tab (creating it if needed)."""
        ws = self._get_or_create_worksheet(
            LOGS_TAB, rows=1000, cols=len(LOGS_HEADERS)
        )
        if not ws.row_values(1):
            ws.update(
                range_name="A1:J1",
                values=[LOGS_HEADERS],
                value_input_option="RAW",
            )
        row = [
            timestamp,
            mode,
            status,
            trigger,
            provider_and_model,
            str(processed),
            str(succeeded),
            str(failed),
            error_summary[:500],
            run_url,
        ]
        ws.append_row(row, value_input_option="RAW")
