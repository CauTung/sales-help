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
    """Map a ProspectReport to the exact 21-column Leads row (A-U)."""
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
        """Idempotently initialize Leads, Config, Blacklist, and Logs tabs with formatting."""
        leads_ws = self._get_or_create_worksheet(LEADS_TAB, rows=1000, cols=22)
        config_ws = self._get_or_create_worksheet(CONFIG_TAB, rows=100, cols=6)
        blacklist_ws = self._get_or_create_worksheet(BLACKLIST_TAB, rows=500, cols=4)
        logs_ws = self._get_or_create_worksheet(LOGS_TAB, rows=1000, cols=len(LOGS_HEADERS))

        # Ensure Leads headers
        first_row = leads_ws.row_values(1)
        if not first_row:
            leads_ws.update(
                range_name="A1:U1",
                values=[LEADS_HEADERS],
                value_input_option="RAW",
            )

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

        navy = _hex_rgb("#1E293B")
        white = _hex_rgb("#FFFFFF")
        stripe = _hex_rgb("#F8FAFC")
        text_dark = _hex_rgb("#0F172A")
        text_muted = _hex_rgb("#64748B")
        text_sources = _hex_rgb("#334155")
        border_soft = {"style": "SOLID", "color": _hex_rgb("#E2E8F0")}
        border_head = {"style": "SOLID_MEDIUM", "color": _hex_rgb("#0F172A")}

        requests_body: list[dict[str, Any]] = [
            # Freeze Row 1 and Cols A:G on Leads
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": leads_ws.id,
                        "gridProperties": {
                            "frozenRowCount": 1,
                            "frozenColumnCount": 7,
                        },
                    },
                    "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
                }
            },
            # Freeze Row 1 on Config, Blacklist, and Logs (ensure Logs is visible)
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": config_ws.id,
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "gridProperties.frozenRowCount",
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": blacklist_ws.id,
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "gridProperties.frozenRowCount",
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": logs_ws.id,
                        "hidden": False,
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "hidden,gridProperties.frozenRowCount",
                }
            },
            # Status dropdown on B2:B1000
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
                                    "foregroundColor": text_sources,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(wrapStrategy,textFormat)",
                    }
                },
                {
                    "repeatCell": {
                        "range": _grid_range(leads_ws.id, 1, 1000, 19, 20),
                        "cell": {
                            "userEnteredFormat": {
                                "wrapStrategy": "WRAP",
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
            ]
        )
        for col_idx in (1, 2, 3, 7, 20):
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

        # Balanced column widths (px)
        col_widths_by_sheet = {
            leads_ws.id: [
                120, 132, 82, 108, 155, 165, 205, 72, 320, 350, 260,
                300, 300, 260, 280, 250, 270, 280, 280, 240, 135,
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

        # High-contrast conditional formatting badges (only if no rules exist yet)
        def _add_badge_rules(
            sheet_id: int,
            col_idx: int,
            specs: list[tuple[str, str, str, bool]],
            start_index: int = 0,
        ) -> None:
            for offset, (label, bg_hex, fg_hex, bold) in enumerate(specs):
                requests_body.append(
                    {
                        "addConditionalFormatRule": {
                            "index": start_index + offset,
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

        existing_cf = sheet_meta_by_id.get(leads_ws.id, {}).get(
            "conditionalFormats", []
        )
        if not existing_cf:
            _add_badge_rules(
                leads_ws.id,
                2,
                [
                    ("HIGH", "#DCFCE7", "#166534", True),
                    ("MEDIUM", "#FEF3C7", "#92400E", True),
                    ("LOW", "#F1F5F9", "#475569", True),
                ],
                start_index=0,
            )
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
                start_index=3,
            )

        existing_logs_cf = sheet_meta_by_id.get(logs_ws.id, {}).get(
            "conditionalFormats", []
        )
        if not existing_logs_cf:
            _add_badge_rules(
                logs_ws.id,
                2,
                [
                    ("SUCCESS", "#DCFCE7", "#166534", True),
                    ("PARTIAL", "#FEF3C7", "#92400E", True),
                    ("FAILED", "#FEE2E2", "#991B1B", True),
                    ("NO_WORK", "#F1F5F9", "#475569", False),
                ],
                start_index=0,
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
