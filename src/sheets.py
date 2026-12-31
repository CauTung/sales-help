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
    ["DAILY_LIMIT", "25", True, "", "Số lượng prospect tối đa tìm mỗi ngày"],
    [
        "QUERY",
        '"Head of eCommerce" Shopify Australia',
        True,
        "AU",
        "Client - eCommerce leader tại Úc",
    ],
    [
        "QUERY",
        '"Founder" OR "CEO" Shopify "United States"',
        True,
        "US",
        "Client - Founder/CEO thương hiệu eCommerce tại Mỹ",
    ],
    [
        "QUERY",
        '"Director of eCommerce" Canada',
        True,
        "CA",
        "Client - Director eCommerce tại Canada",
    ],
    [
        "QUERY",
        '"Shopify Partner" OR "eCommerce Agency" Founder Australia',
        True,
        "AU",
        "Partner - Agency cần đối tác tech",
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
            # Bold header row on Leads
            {
                "repeatCell": {
                    "range": {
                        "sheetId": leads_ws.id,
                        "startRowIndex": 0,
                        "endRowIndex": 1,
                        "startColumnIndex": 0,
                        "endColumnIndex": len(LEADS_HEADERS),
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "textFormat": {"bold": True},
                            "backgroundColor": {
                                "red": 0.91,
                                "green": 0.94,
                                "blue": 0.98,
                            },
                        }
                    },
                    "fields": "userEnteredFormat(textFormat,backgroundColor)",
                }
            },
            # Status dropdown on B2:B1000
            {
                "setDataValidation": {
                    "range": {
                        "sheetId": leads_ws.id,
                        "startRowIndex": 1,
                        "endRowIndex": 1000,
                        "startColumnIndex": 1,
                        "endColumnIndex": 2,
                    },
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
                    "range": {
                        "sheetId": config_ws.id,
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
            },
        ]

        # Add Priority conditional formatting (C2:C1000) only if no rules exist yet
        existing_cf = sheet_meta_by_id.get(leads_ws.id, {}).get(
            "conditionalFormats", []
        )
        if not existing_cf:
            priority_colors = [
                ("HIGH", {"red": 0.85, "green": 0.95, "blue": 0.85}),
                ("MEDIUM", {"red": 1.0, "green": 0.95, "blue": 0.8}),
                ("LOW", {"red": 0.92, "green": 0.92, "blue": 0.92}),
            ]
            for idx, (label, bg_color) in enumerate(priority_colors):
                requests_body.append(
                    {
                        "addConditionalFormatRule": {
                            "index": idx,
                            "rule": {
                                "ranges": [
                                    {
                                        "sheetId": leads_ws.id,
                                        "startRowIndex": 1,
                                        "endRowIndex": 1000,
                                        "startColumnIndex": 2,
                                        "endColumnIndex": 3,
                                    }
                                ],
                                "booleanRule": {
                                    "condition": {
                                        "type": "TEXT_EQ",
                                        "values": [{"userEnteredValue": label}],
                                    },
                                    "format": {"backgroundColor": bg_color},
                                },
                            },
                        }
                    }
                )

        # Freeze Row 1 and style headers on Logs
        requests_body.extend(
            [
                {
                    "updateSheetProperties": {
                        "properties": {
                            "sheetId": logs_ws.id,
                            "gridProperties": {"frozenRowCount": 1},
                        },
                        "fields": "gridProperties.frozenRowCount",
                    }
                },
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": logs_ws.id,
                            "startRowIndex": 0,
                            "endRowIndex": 1,
                            "startColumnIndex": 0,
                            "endColumnIndex": len(LOGS_HEADERS),
                        },
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {"bold": True},
                                "backgroundColor": {
                                    "red": 0.91,
                                    "green": 0.94,
                                    "blue": 0.98,
                                },
                            }
                        },
                        "fields": "userEnteredFormat(textFormat,backgroundColor)",
                    }
                },
            ]
        )

        # Add Status conditional formatting on Logs!C2:C1000 only if no rules exist yet
        existing_logs_cf = sheet_meta_by_id.get(logs_ws.id, {}).get(
            "conditionalFormats", []
        )
        if not existing_logs_cf:
            log_status_colors = [
                ("SUCCESS", {"red": 0.85, "green": 0.95, "blue": 0.85}),
                ("PARTIAL", {"red": 1.0, "green": 0.95, "blue": 0.8}),
                ("FAILED", {"red": 0.98, "green": 0.85, "blue": 0.85}),
                ("NO_WORK", {"red": 0.92, "green": 0.92, "blue": 0.92}),
            ]
            for idx, (label, bg_color) in enumerate(log_status_colors):
                requests_body.append(
                    {
                        "addConditionalFormatRule": {
                            "index": idx,
                            "rule": {
                                "ranges": [
                                    {
                                        "sheetId": logs_ws.id,
                                        "startRowIndex": 1,
                                        "endRowIndex": 1000,
                                        "startColumnIndex": 2,
                                        "endColumnIndex": 3,
                                    }
                                ],
                                "booleanRule": {
                                    "condition": {
                                        "type": "TEXT_EQ",
                                        "values": [{"userEnteredValue": label}],
                                    },
                                    "format": {"backgroundColor": bg_color},
                                },
                            },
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
