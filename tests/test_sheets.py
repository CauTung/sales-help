"""Tests for Google Sheets mapping, config/blacklist parsing, and follow-up updates."""

from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock

from src.schemas import FollowUpDraft, ProspectReport
from src.sheets import (
    BLACKLIST_TAB,
    CONFIG_DEFAULT_ROWS,
    CONFIG_TAB,
    GUIDE_ROWS,
    GUIDE_TAB,
    LEADS_HEADERS,
    LEADS_TAB,
    LOGS_HEADERS,
    LOGS_TAB,
    SheetsClient,
    load_service_account_info,
    report_to_row,
)


def _sample_report() -> ProspectReport:
    return ProspectReport(
        full_name="Alex Chen",
        linkedin_url="https://www.linkedin.com/in/alex-chen",
        role_and_company="Head of eCommerce @ BrandX",
        market="AU",
        segment="Client",
        priority="HIGH",
        wgt_quick_angle="Tối ưu Shopify Plus tại Úc.",
        profile_overview="[Verified] Head of eCommerce.",
        company_intelligence="[Verified] BrandX bán DTC.",
        recent_activities="[Unknown] Không có tin mới.",
        networking_opportunities="Hệ thống tích hợp.",
        personal_relevance="Hành trình nghề nghiệp đáng học hỏi.",
        wgt_business_relevance="Tiềm năng khách hàng.",
        priority_assessment="HIGH do vị trí + thị trường.",
        recommended_approach="Hỏi thăm tự nhiên.",
        suggested_linkedin_message="Hi Alex, saw BrandX's recent Shopify Plus expansion in Australia—always interesting to follow how DTC teams scale operations there. Would love to connect!",
        sources_and_verification=[
            "https://www.linkedin.com/in/alex-chen",
            "https://brandx.example.com",
        ],
    )


def test_leads_headers_match_exact_22_columns() -> None:
    assert len(LEADS_HEADERS) == 22
    assert LEADS_HEADERS[0] == "Lead ID"  # A
    assert LEADS_HEADERS[1] == "Status"  # B
    assert LEADS_HEADERS[2] == "Priority"  # C
    assert LEADS_HEADERS[9] == "Suggested Follow-up Message"  # J
    assert LEADS_HEADERS[10] == "Latest Activity (Post-Accept)"  # K
    assert LEADS_HEADERS[18] == "8. Recommended Approach"  # S
    assert LEADS_HEADERS[19] == "9. Suggested LinkedIn Message"  # T
    assert LEADS_HEADERS[20] == "11. Sources & Verification"  # U
    assert LEADS_HEADERS[21] == "Created At"  # V


def test_report_to_row_alignment() -> None:
    row = report_to_row("abc123def456", _sample_report(), "2026-12-31 06:30")
    assert len(row) == 22
    assert row[0] == "abc123def456"
    assert row[1] == "New"
    assert row[2] == "HIGH"
    assert row[5] == "https://www.linkedin.com/in/alex-chen"
    assert row[9] == ""
    assert row[10] == ""
    assert row[19].startswith("Hi Alex,")
    assert row[20] == "https://www.linkedin.com/in/alex-chen\nhttps://brandx.example.com"
    assert row[21] == "2026-12-31 06:30"


def test_load_service_account_info_raw_and_base64_and_file(tmp_path) -> None:
    payload = {"type": "service_account", "project_id": "demo-proj"}
    raw = json.dumps(payload)
    b64 = base64.b64encode(raw.encode("utf-8")).decode("utf-8")
    key_file = tmp_path / "sa.json"
    key_file.write_text(raw, encoding="utf-8")

    assert load_service_account_info(raw) == payload
    assert load_service_account_info(b64) == payload
    assert load_service_account_info(str(key_file)) == payload


def test_append_lead_uses_raw_value_input_option() -> None:
    leads_ws = MagicMock()
    spreadsheet = MagicMock()
    spreadsheet.worksheet.return_value = leads_ws

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    client.append_lead("abc123def456", _sample_report(), "2026-12-31 06:30")

    leads_ws.append_row.assert_called_once()
    _, kwargs = leads_ws.append_row.call_args
    assert kwargs["value_input_option"] == "RAW"


def test_get_config_and_blacklist() -> None:
    config_ws = MagicMock()
    config_ws.get_all_values.return_value = [
        ["Key", "Value", "Enabled", "Market", "Notes"],
        ["DAILY_LIMIT", "15", "TRUE", "", "Custom limit"],
        ["QUERY", '"Head of eCommerce" Australia', "TRUE", "AU", "Active"],
        ["QUERY", '"CTO" Canada', "FALSE", "CA", "Disabled"],
    ]

    blacklist_ws = MagicMock()
    blacklist_ws.get_all_values.return_value = [
        ["Value", "Type", "Reason"],
        ["https://au.linkedin.com/in/skip-me/", "linkedin", "Already connected"],
        ["https://www.oldclient.example.com", "domain", "Existing client"],
    ]

    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda name: (
        config_ws if name == CONFIG_TAB else blacklist_ws
    )

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    limit, queries = client.get_config()
    assert limit == 15
    assert queries == [{"query": '"Head of eCommerce" Australia', "market": "AU"}]

    urls, domains = client.get_blacklist()
    assert urls == {"https://www.linkedin.com/in/skip-me"}
    assert domains == {"oldclient.example.com"}


def test_get_accepted_leads_and_update_followup_row() -> None:
    leads_ws = MagicMock()
    row_ready = [""] * 21
    row_ready[0] = "id1"
    row_ready[1] = "Accepted"
    row_ready[4] = "Alex Chen"
    row_ready[5] = "https://www.linkedin.com/in/alex-chen"
    row_ready[6] = "Head of eCommerce @ BrandX"
    row_ready[9] = ""  # blank -> eligible

    row_already_drafted = [""] * 21
    row_already_drafted[0] = "id2"
    row_already_drafted[1] = "Accepted"
    row_already_drafted[4] = "Maya Patel"
    row_already_drafted[9] = "Already drafted message"

    row_new = [""] * 21
    row_new[0] = "id3"
    row_new[1] = "New"
    row_new[4] = "Sam Lee"

    leads_ws.get_all_values.return_value = [
        LEADS_HEADERS,
        row_ready,
        row_already_drafted,
        row_new,
    ]

    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda name: leads_ws if name == LEADS_TAB else MagicMock()

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    eligible = client.get_accepted_leads_for_followup()
    assert len(eligible) == 1
    assert eligible[0]["row_number"] == 2
    assert eligible[0]["Full Name"] == "Alex Chen"

    draft = FollowUpDraft(
        latest_activity_summary="[Verified] New store launch.",
        suggested_message="Hi Alex, congrats on the new store launch!",
    )
    client.update_followup_row(row_number=2, draft=draft)

    leads_ws.batch_update.assert_called_once()
    args, kwargs = leads_ws.batch_update.call_args
    assert kwargs["value_input_option"] == "RAW"
    updates = {item["range"]: item["values"] for item in args[0]}
    assert updates == {
        "B2": [["Ready to Message"]],
        "J2": [["Hi Alex, congrats on the new store launch!"]],
        "K2": [["[Verified] New store launch."]],
    }


def test_logs_headers_and_append_run_log() -> None:
    assert len(LOGS_HEADERS) == 10
    assert LOGS_HEADERS[0] == "Timestamp"
    assert LOGS_HEADERS[2] == "Status"
    assert LOGS_HEADERS[8] == "Error Summary"
    assert LOGS_HEADERS[9] == "Run URL"

    logs_ws = MagicMock()
    logs_ws.row_values.return_value = []
    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda name: logs_ws if name == LOGS_TAB else MagicMock()

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    long_error = "E" * 700
    client.append_run_log(
        timestamp="2026-12-31 15:50:00",
        mode="discover",
        status="PARTIAL",
        trigger="workflow_dispatch",
        provider_and_model="tavily / gemini-3.5-flash-lite",
        processed=3,
        succeeded=2,
        failed=1,
        error_summary=long_error,
        run_url="https://github.com/example/repo/actions/runs/123",
    )

    logs_ws.update.assert_called_once_with(
        range_name="A1:J1",
        values=[LOGS_HEADERS],
        value_input_option="RAW",
    )
    logs_ws.append_row.assert_called_once()
    appended_row = logs_ws.append_row.call_args.args[0]
    assert len(appended_row) == 10
    assert appended_row[1] == "discover"
    assert appended_row[2] == "PARTIAL"
    assert len(appended_row[8]) == 500
    assert logs_ws.append_row.call_args.kwargs["value_input_option"] == "RAW"


def test_config_default_rows_for_100_per_day() -> None:
    assert CONFIG_DEFAULT_ROWS[1][0] == "DAILY_LIMIT"
    assert CONFIG_DEFAULT_ROWS[1][1] == "100"
    query_rows = [r for r in CONFIG_DEFAULT_ROWS[2:] if r[0] == "QUERY"]
    assert len(query_rows) == 16
    assert {r[3] for r in query_rows} == {"AU", "US", "CA"}


def test_append_leads_batch_uses_raw_value_input_option() -> None:
    leads_ws = MagicMock()
    spreadsheet = MagicMock()
    spreadsheet.worksheet.return_value = leads_ws

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    client.append_leads_batch(
        [
            ("id1", _sample_report(), "2026-12-31 06:30"),
            ("id2", _sample_report(), "2026-12-31 06:30"),
        ]
    )

    leads_ws.append_rows.assert_called_once()
    rows_arg = leads_ws.append_rows.call_args.args[0]
    assert len(rows_arg) == 2
    assert leads_ws.append_rows.call_args.kwargs["value_input_option"] == "RAW"


def test_sync_config_updates_limit_and_appends_only_missing_queries() -> None:
    config_ws = MagicMock()
    config_ws.id = 123
    existing_query = CONFIG_DEFAULT_ROWS[2][1]
    config_ws.get_all_values.return_value = [
        ["Key", "Value", "Enabled", "Market", "Notes"],
        ["DAILY_LIMIT", "25", "TRUE", "", "Old limit"],
        ["QUERY", existing_query, "TRUE", "AU", "Already present"],
    ]

    spreadsheet = MagicMock()
    spreadsheet.worksheet.return_value = config_ws

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    result = client.sync_config(target_daily_limit=100)

    assert result == {"updated_limit": 100, "added_queries": 15}
    config_ws.update.assert_called_once_with(
        range_name="B2",
        values=[["100"]],
        value_input_option="RAW",
    )
    config_ws.append_rows.assert_called_once()
    appended = config_ws.append_rows.call_args.args[0]
    assert len(appended) == 15
    assert all(r[1].lower() != existing_query.lower() for r in appended)


def test_init_sheet_creates_guide_and_ux_layout() -> None:
    def _make_ws(sheet_id: int, row1: list[str], all_vals: list[list[str]]) -> MagicMock:
        ws = MagicMock()
        ws.id = sheet_id
        ws.row_values.return_value = row1
        ws.get_all_values.return_value = all_vals
        return ws

    guide_ws = _make_ws(10, [], [])
    leads_ws = _make_ws(20, LEADS_HEADERS, [LEADS_HEADERS])
    config_ws = _make_ws(30, ["Key", "Value"], [["Key", "Value"]])
    blacklist_ws = _make_ws(40, ["Value", "Type"], [["Value", "Type"]])
    logs_ws = _make_ws(50, LOGS_HEADERS, [LOGS_HEADERS])
    ws_map = {
        GUIDE_TAB: guide_ws,
        LEADS_TAB: leads_ws,
        CONFIG_TAB: config_ws,
        BLACKLIST_TAB: blacklist_ws,
        LOGS_TAB: logs_ws,
    }

    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda title: ws_map[title]
    spreadsheet.fetch_sheet_metadata.return_value = {
        "sheets": [
            {
                "properties": {
                    "sheetId": 20,
                    "gridProperties": {"rowCount": 50},
                }
            }
        ]
    }

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    client.init_sheet()

    # Guide tab is cleared and refreshed with USER_ENTERED formulas
    guide_ws.clear.assert_called_once()
    guide_ws.update.assert_called_once()
    guide_kwargs = guide_ws.update.call_args.kwargs
    assert guide_kwargs["range_name"] == f"A1:E{len(GUIDE_ROWS)}"
    assert guide_kwargs["value_input_option"] == "USER_ENTERED"
    assert guide_kwargs["values"][5][0] == "=COUNTA(Leads!E2:E)"
    assert "Accepted" in guide_kwargs["values"][5][3]

    requests = spreadsheet.batch_update.call_args.args[0]["requests"]

    # Leads freezes 5 columns (A:E) and sits at tab index 1
    leads_props = next(
        r["updateSheetProperties"]["properties"]
        for r in requests
        if "updateSheetProperties" in r
        and r["updateSheetProperties"]["properties"]["sheetId"] == 20
    )
    assert leads_props["index"] == 1
    assert leads_props["gridProperties"]["frozenColumnCount"] == 5

    # Hide Lead ID (Col A: 0..1)
    assert any(
        "updateDimensionProperties" in r
        and r["updateDimensionProperties"]["range"]["sheetId"] == 20
        and r["updateDimensionProperties"]["range"]["startIndex"] == 0
        and r["updateDimensionProperties"]["range"]["endIndex"] == 1
        and r["updateDimensionProperties"]["properties"].get("hiddenByUser") is True
        for r in requests
    )

    # Group and collapse deep-dive columns L:U (11..21)
    assert any(
        "addDimensionGroup" in r
        and r["addDimensionGroup"]["range"]["sheetId"] == 20
        and r["addDimensionGroup"]["range"]["startIndex"] == 11
        and r["addDimensionGroup"]["range"]["endIndex"] == 21
        for r in requests
    )
    assert any(
        "updateDimensionProperties" in r
        and r["updateDimensionProperties"]["range"]["sheetId"] == 20
        and r["updateDimensionProperties"]["range"]["startIndex"] == 11
        and r["updateDimensionProperties"]["range"]["endIndex"] == 21
        and r["updateDimensionProperties"]["properties"].get("hiddenByUser") is True
        for r in requests
    )
    # Created At (Col V: 21..22) remains visible
    assert any(
        "updateDimensionProperties" in r
        and r["updateDimensionProperties"]["range"]["sheetId"] == 20
        and r["updateDimensionProperties"]["range"]["startIndex"] == 21
        and r["updateDimensionProperties"]["range"]["endIndex"] == 22
        and r["updateDimensionProperties"]["properties"].get("hiddenByUser") is False
        for r in requests
    )

    # L:U body cells use CLIP wrap strategy
    assert any(
        "repeatCell" in r
        and r["repeatCell"]["range"]
        == {
            "sheetId": 20,
            "startRowIndex": 1,
            "endRowIndex": 1000,
            "startColumnIndex": 11,
            "endColumnIndex": 21,
        }
        and r["repeatCell"]["cell"]["userEnteredFormat"].get("wrapStrategy") == "CLIP"
        for r in requests
    )

    # Segment conditional formatting (col 3) is added with index=0
    assert any(
        "addConditionalFormatRule" in r
        and r["addConditionalFormatRule"]["index"] == 0
        and r["addConditionalFormatRule"]["rule"]["ranges"][0]["sheetId"] == 20
        and r["addConditionalFormatRule"]["rule"]["ranges"][0]["startColumnIndex"] == 3
        for r in requests
    )

    # Blacklist Type dropdown (col 1) and header notes are present
    assert any(
        "setDataValidation" in r
        and r["setDataValidation"]["range"]["sheetId"] == 40
        and r["setDataValidation"]["range"]["startColumnIndex"] == 1
        and [
            v["userEnteredValue"]
            for v in r["setDataValidation"]["rule"]["condition"]["values"]
        ]
        == ["linkedin", "domain"]
        for r in requests
    )
    assert any(
        "updateCells" in r
        and r["updateCells"]["range"]["sheetId"] == 20
        and r["updateCells"]["fields"] == "note"
        for r in requests
    )


def test_init_sheet_is_idempotent_for_groups_and_cf() -> None:
    def _make_ws(sheet_id: int, row1: list[str]) -> MagicMock:
        ws = MagicMock()
        ws.id = sheet_id
        ws.row_values.return_value = row1
        ws.get_all_values.return_value = [row1] if row1 else []
        return ws

    ws_map = {
        GUIDE_TAB: _make_ws(10, []),
        LEADS_TAB: _make_ws(20, LEADS_HEADERS),
        CONFIG_TAB: _make_ws(30, ["Key", "Value"]),
        BLACKLIST_TAB: _make_ws(40, ["Value", "Type"]),
        LOGS_TAB: _make_ws(50, LOGS_HEADERS),
    }

    def _cf_rule(col_idx: int) -> dict:
        return {
            "ranges": [
                {
                    "sheetId": 20,
                    "startRowIndex": 1,
                    "endRowIndex": 1000,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1,
                }
            ]
        }

    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda title: ws_map[title]
    spreadsheet.fetch_sheet_metadata.return_value = {
        "sheets": [
            {
                "properties": {"sheetId": 20, "gridProperties": {"rowCount": 120}},
                "bandedRanges": [{"bandedRangeId": 1}],
                "columnGroups": [
                    {"range": {"sheetId": 20, "dimension": "COLUMNS", "startIndex": 11, "endIndex": 21}}
                ],
                "conditionalFormats": [_cf_rule(1), _cf_rule(2), _cf_rule(3)],
            },
            {"properties": {"sheetId": 30}, "bandedRanges": [{"bandedRangeId": 2}]},
            {"properties": {"sheetId": 40}, "bandedRanges": [{"bandedRangeId": 3}]},
            {
                "properties": {"sheetId": 50},
                "bandedRanges": [{"bandedRangeId": 4}],
                "conditionalFormats": [
                    {
                        "ranges": [
                            {
                                "sheetId": 50,
                                "startRowIndex": 1,
                                "endRowIndex": 1000,
                                "startColumnIndex": 2,
                                "endColumnIndex": 3,
                            }
                        ]
                    }
                ],
            },
        ]
    }

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    client.init_sheet()

    requests = spreadsheet.batch_update.call_args.args[0]["requests"]
    assert not any("addDimensionGroup" in r for r in requests)
    assert not any("addBanding" in r for r in requests)
    assert not any("addConditionalFormatRule" in r for r in requests)


def test_init_sheet_migrates_legacy_21_col_leads_to_22_cols() -> None:
    legacy_headers = [h for h in LEADS_HEADERS if h != "9. Suggested LinkedIn Message"]
    assert len(legacy_headers) == 21
    assert legacy_headers[19] == "11. Sources & Verification"

    def _make_ws(sheet_id: int, row1: list[str]) -> MagicMock:
        ws = MagicMock()
        ws.id = sheet_id
        ws.row_values.return_value = row1
        ws.get_all_values.return_value = [row1] if row1 else []
        return ws

    leads_ws = _make_ws(20, legacy_headers)
    ws_map = {
        GUIDE_TAB: _make_ws(10, []),
        LEADS_TAB: leads_ws,
        CONFIG_TAB: _make_ws(30, ["Key", "Value"]),
        BLACKLIST_TAB: _make_ws(40, ["Value", "Type"]),
        LOGS_TAB: _make_ws(50, LOGS_HEADERS),
    }

    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda title: ws_map[title]
    spreadsheet.fetch_sheet_metadata.return_value = {
        "sheets": [
            {
                "properties": {"sheetId": 20, "gridProperties": {"rowCount": 40}},
                "columnGroups": [
                    {
                        "range": {
                            "sheetId": 20,
                            "dimension": "COLUMNS",
                            "startIndex": 11,
                            "endIndex": 20,
                        }
                    }
                ],
            }
        ]
    }

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    client.init_sheet()

    # First batch_update inserts Column T (index 19..20) before rewriting headers
    assert spreadsheet.batch_update.call_count == 2
    migration_requests = spreadsheet.batch_update.call_args_list[0].args[0]["requests"]
    assert migration_requests == [
        {
            "insertDimension": {
                "range": {
                    "sheetId": 20,
                    "dimension": "COLUMNS",
                    "startIndex": 19,
                    "endIndex": 20,
                },
                "inheritFromBefore": True,
            }
        }
    ]
    leads_ws.update.assert_called_once_with(
        range_name="A1:V1",
        values=[LEADS_HEADERS],
        value_input_option="RAW",
    )

    # Second batch_update replaces old 11..20 group with 11..21 group
    style_requests = spreadsheet.batch_update.call_args_list[1].args[0]["requests"]
    assert any(
        "deleteDimensionGroup" in r
        and r["deleteDimensionGroup"]["range"]["startIndex"] == 11
        and r["deleteDimensionGroup"]["range"]["endIndex"] == 20
        for r in style_requests
    )
    assert any(
        "addDimensionGroup" in r
        and r["addDimensionGroup"]["range"]["startIndex"] == 11
        and r["addDimensionGroup"]["range"]["endIndex"] == 21
        for r in style_requests
    )


def test_get_leads_missing_suggested_message_and_update_cell() -> None:
    leads_ws = MagicMock()
    row_missing = [""] * 22
    row_missing[0] = "id1"
    row_missing[4] = "Alex Chen"
    row_missing[18] = "Hỏi thăm tự nhiên về thị trường Úc."
    row_missing[19] = ""

    row_filled = [""] * 22
    row_filled[0] = "id2"
    row_filled[4] = "Maya Patel"
    row_filled[18] = "Hỏi thăm về Shopify Plus."
    row_filled[19] = "Hi Maya, already filled."

    row_no_approach = [""] * 22
    row_no_approach[0] = "id3"
    row_no_approach[4] = "Sam Lee"
    row_no_approach[18] = ""
    row_no_approach[19] = ""

    leads_ws.get_all_values.return_value = [
        LEADS_HEADERS,
        row_missing,
        row_filled,
        row_no_approach,
    ]
    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda name: (
        leads_ws if name == LEADS_TAB else MagicMock()
    )

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)
    missing = client.get_leads_missing_suggested_message()
    assert len(missing) == 1
    assert missing[0]["row_number"] == 2
    assert missing[0]["Full Name"] == "Alex Chen"

    client.update_suggested_message_cell(2, "Hi Alex, would love to connect!")
    leads_ws.update.assert_called_once_with(
        range_name="T2",
        values=[["Hi Alex, would love to connect!"]],
        value_input_option="RAW",
    )


def test_fix_linkedin_urls_updates_col_f_and_col_u_and_supports_dry_run() -> None:
    leads_ws = MagicMock()
    row_encoded = [""] * 22
    row_encoded[0] = "id1"
    row_encoded[5] = "https://www.linkedin.com/in/jo%c3%a3o-marcos-rodrigues-33a29016a"
    row_encoded[20] = (
        "https://www.linkedin.com/in/jo%c3%a3o-marcos-rodrigues-33a29016a\n"
        "https://brandx.example.com"
    )

    row_clean = [""] * 22
    row_clean[0] = "id2"
    row_clean[5] = "https://www.linkedin.com/in/alex-chen"
    row_clean[20] = "https://www.linkedin.com/in/alex-chen\nhttps://other.example.com"

    row_invalid = [""] * 22
    row_invalid[0] = "id3"
    row_invalid[5] = "https://www.linkedin.com/in/bad%ZZslug"
    row_invalid[20] = "https://brandy.example.com"

    leads_ws.get_all_values.return_value = [
        LEADS_HEADERS,
        row_encoded,
        row_clean,
        row_invalid,
    ]
    spreadsheet = MagicMock()
    spreadsheet.worksheet.side_effect = lambda name: (
        leads_ws if name == LEADS_TAB else MagicMock()
    )

    client = SheetsClient(sheet_id="sheet-1", spreadsheet=spreadsheet)

    # Dry run does not write
    dry_result = client.fix_linkedin_urls(dry_run=True)
    assert dry_result == {
        "scanned": 3,
        "fixed_rows": 1,
        "updated_cells": 2,
        "invalid_urls": 1,
    }
    leads_ws.batch_update.assert_not_called()

    # Live run batch updates only changed cells with RAW
    live_result = client.fix_linkedin_urls(dry_run=False)
    assert live_result == dry_result
    leads_ws.batch_update.assert_called_once()
    args, kwargs = leads_ws.batch_update.call_args
    assert kwargs["value_input_option"] == "RAW"
    updates = {item["range"]: item["values"] for item in args[0]}
    expected_url = "https://www.linkedin.com/in/jo%C3%A3o-marcos-rodrigues-33a29016a"
    assert updates == {
        "F2": [[expected_url]],
        "U2": [[f"{expected_url}\nhttps://brandx.example.com"]],
    }
