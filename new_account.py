# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import csv
from datetime import date, datetime
from html import escape
from io import BytesIO, StringIO
import re
from typing import Any, Iterable, Sequence
from uuid import uuid4

import httpx
from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from openpyxl import load_workbook

from config import (
    NEW_ACCOUNT_MAX_ROWS,
    NEW_ACCOUNT_PASSWORD,
    SQUAD_API_KEY,
    USE_PRODUCTION,
)
from db import (
    find_existing_virtual_account,
    get_available_beneficiary_accounts,
    get_bank_info_by_account_no,
    get_beneficiary_account_candidates,
    get_customer_by_identifier,
    get_squad_api_key_by_account_no,
    insert_virtual_account,
    list_virtual_accounts,
)
from logger import log
from squad import create_virtual_account


router = APIRouter()
_IMPORT_JOBS: dict[str, dict[str, Any]] = {}
_PENDING_CONFIRMATIONS: dict[str, dict[str, Any]] = {}

_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "customer_identifier": (
        "customer_identifier",
        "customer_code",
        "customer_id",
        "customer",
        "code",
        "客户标识",
        "客户编码",
        "客户代码",
    ),
    "customer_code": ("customer_code", "erp_customer_code", "customer_no", "erp_code"),
    "business_name": (
        "business_name",
        "company_name",
        "company",
        "business",
        "enterprise_name",
        "企业名称",
        "公司名称",
        "商户名称",
    ),
    "mobile_num": (
        "mobile_num",
        "mobile",
        "phone",
        "phone_number",
        "telephone",
        "手机号",
        "手机",
        "电话",
        "联系电话",
    ),
    "bvn": ("bvn",),
    "beneficiary_account": (
        "beneficiary_account",
        "beneficiary",
        "account_no",
        "account_number",
        "bank_account",
        "beneficiary bank account",
        "结算账户",
        "收款账户",
        "银行账号",
        "银行账户",
    ),
}

_FIELD_LABELS: dict[str, str] = {
    "customer_identifier": "customer_identifier",
    "business_name": "business_name",
    "mobile_num": "mobile_num",
    "bvn": "bvn",
    "beneficiary_account": "beneficiary_account",
}

_REQUIRED_FIELDS: tuple[str, ...] = (
    "customer_identifier",
    "business_name",
    "mobile_num",
    "bvn",
    "beneficiary_account",
)

_TEMPLATE_CSV = "\ufeffcustomer_identifier,bvn\r\nSOK0001,12345678901\r\n"


def _normalize_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    return re.sub(r"[\s\-_./\\()]+", "", text)


_COLUMN_LOOKUP = {
    _normalize_key(alias): field
    for field, aliases in _COLUMN_ALIASES.items()
    for alias in aliases
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return format(value, "f").rstrip("0").rstrip(".")
    return str(value).strip()


def _normalize_mobile(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if digits and len(digits) < 11:
        return digits.rjust(11, "0")
    return digits or (value or "").strip()


def _normalize_account(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def _sanitize_business_name(value: str) -> str:
    text = " ".join((value or "").strip().split())
    if not text:
        return ""
    return re.sub(r"^[A-Za-z]{1,9}-\s*", "", text, count=1).strip()


def _build_record(header_map: dict[str, int], row: Sequence[Any]) -> dict[str, str]:
    record = {
        field: _text(row[index]) if index < len(row) else ""
        for field, index in header_map.items()
    }
    record["customer_identifier"] = (
        record.get("customer_identifier")
        or record.get("customer_code")
        or ""
    ).strip()
    record["customer_code"] = (
        record.get("customer_code")
        or record.get("customer_identifier")
        or ""
    ).strip()
    record["business_name"] = _sanitize_business_name(record.get("business_name", ""))
    record["mobile_num"] = _normalize_mobile(record.get("mobile_num", ""))
    record["bvn"] = _text(record.get("bvn", ""))
    record["beneficiary_account"] = _normalize_account(record.get("beneficiary_account", ""))
    return record


def _parse_tabular_rows(rows: Iterable[Sequence[Any]], source_name: str) -> list[tuple[int, dict[str, str]]]:
    all_rows = list(rows)
    header_row_num = 0
    header_values: Sequence[Any] | None = None

    for row_num, row in enumerate(all_rows, start=1):
        if any(_text(cell) for cell in row):
            header_row_num = row_num
            header_values = row
            break

    if not header_values:
        raise ValueError(f"{source_name} 文件为空，未找到表头。 / {source_name} is empty and no header row was found.")

    header_map: dict[str, int] = {}
    for index, raw_header in enumerate(header_values):
        field = _COLUMN_LOOKUP.get(_normalize_key(raw_header))
        if field and field not in header_map:
            header_map[field] = index

    if "customer_identifier" not in header_map and "customer_code" not in header_map:
        raise ValueError(
            "表头缺少 customer_identifier/customer_code 列。 / Missing customer_identifier/customer_code column."
        )
    if "bvn" not in header_map:
        raise ValueError("表头缺少 bvn 列。 / Missing bvn column.")

    records: list[tuple[int, dict[str, str]]] = []
    for row_num in range(header_row_num + 1, len(all_rows) + 1):
        row = all_rows[row_num - 1]
        if not any(_text(cell) for cell in row):
            continue
        records.append((row_num, _build_record(header_map, row)))

    if not records:
        raise ValueError(
            f"{source_name} 中没有可处理的数据行。 / No data rows were found in the {source_name}."
        )
    if len(records) > NEW_ACCOUNT_MAX_ROWS:
        raise ValueError(
            f"单次最多处理 {NEW_ACCOUNT_MAX_ROWS} 行，当前文件共有 {len(records)} 行。 / "
            f"Up to {NEW_ACCOUNT_MAX_ROWS} rows are allowed per upload; this file has {len(records)} rows."
        )
    return records


def _parse_excel(file_bytes: bytes) -> list[tuple[int, dict[str, str]]]:
    workbook = load_workbook(filename=BytesIO(file_bytes), data_only=True, read_only=False)
    try:
        sheet = workbook.active
        return _parse_tabular_rows(sheet.iter_rows(values_only=True), "Excel")
    finally:
        workbook.close()


def _decode_csv_bytes(file_bytes: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return file_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV 编码无法识别，请使用 UTF-8 或 GB18030。 / CSV encoding is not supported; use UTF-8 or GB18030.")


def _parse_csv(file_bytes: bytes) -> list[tuple[int, dict[str, str]]]:
    text = _decode_csv_bytes(file_bytes)
    reader = csv.reader(StringIO(text))
    return _parse_tabular_rows(list(reader), "CSV")


def _build_payload(record: dict[str, str]) -> dict[str, str]:
    return {
        "customer_identifier": record["customer_identifier"],
        "business_name": record["business_name"],
        "mobile_num": record["mobile_num"],
        "bvn": record["bvn"],
        "beneficiary_account": record["beneficiary_account"],
    }


def _missing_fields(record: dict[str, str]) -> list[str]:
    return [field for field in _REQUIRED_FIELDS if not record.get(field)]


def _extract_message(payload: Any) -> str:
    if isinstance(payload, dict):
        message = str(payload.get("message") or "").strip()
        if message:
            return message
    return ""


def _available_account_lookup(accounts: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    lookup: dict[str, dict[str, str]] = {}
    for item in accounts:
        account_no = _normalize_account(str(item.get("account_no") or ""))
        if not account_no:
            continue
        lookup[account_no] = {
            "account_no": account_no,
            "subject_code": str(item.get("subject_code") or "").strip(),
            "remark": str(item.get("remark") or "").strip(),
            "open_bank": str(item.get("open_bank") or "").strip(),
        }
    return lookup


def _account_option_label(item: dict[str, str]) -> str:
    parts = [item["account_no"]]
    if item.get("open_bank"):
        parts.append(item["open_bank"])
    if item.get("subject_code"):
        parts.append(item["subject_code"])
    if item.get("remark"):
        parts.append(item["remark"])
    return " | ".join(parts)


def _merge_candidate_accounts(
    provided_account: str,
    candidate_accounts: list[dict[str, str]],
    available_lookup: dict[str, dict[str, str]],
) -> list[dict[str, str]]:
    merged: dict[str, dict[str, Any]] = {}

    def add(account_no: str, source: str, reason: str):
        account = _normalize_account(account_no)
        if not account or account not in available_lookup:
            return
        item = merged.setdefault(
            account,
            {
                "account_no": account,
                "source": source,
                "reasons": [],
            },
        )
        if source == "excel":
            item["source"] = "excel"
        if reason and reason not in item["reasons"]:
            item["reasons"].append(reason)

    if provided_account:
        add(provided_account, "excel", "Excel provided / Excel 提供")

    for item in candidate_accounts:
        add(item.get("account_no", ""), item.get("source", ""), item.get("reason", ""))

    ordered = sorted(
        merged.values(),
        key=lambda item: (0 if item["source"] == "excel" else 1, item["account_no"]),
    )
    return [
        {
            "account_no": item["account_no"],
            "source": item["source"],
            "reason": " / ".join(item["reasons"]),
        }
        for item in ordered
    ]


async def _prepare_confirmation_row(
    row_num: int,
    record: dict[str, str],
    available_lookup: dict[str, dict[str, str]],
) -> dict[str, Any]:
    customer_identifier = record.get("customer_identifier", "").strip()
    provided_account = _normalize_account(record.get("beneficiary_account", ""))
    row: dict[str, Any] = {
        "row": str(row_num),
        "create": True,
        "customer_identifier": customer_identifier,
        "customer_code": record.get("customer_code", "").strip() or customer_identifier,
        "bvn": record.get("bvn", "").strip(),
        "business_name": _sanitize_business_name(record.get("business_name", "")),
        "mobile_num": _normalize_mobile(record.get("mobile_num", "")),
        "address_code": "",
        "address": "",
        "beneficiary_account": "",
        "candidate_accounts": [],
        "selection_hint": "",
        "blocking_issues": [],
        "form_issues": [],
        "advisory_issues": [],
    }

    if not customer_identifier:
        row["blocking_issues"].append("customer_identifier 不能为空。 / customer_identifier is required.")
        row["create"] = False
        return row

    if not row["bvn"]:
        row["blocking_issues"].append("bvn 不能为空。 / BVN is required.")
        row["create"] = False
        return row

    customer = await get_customer_by_identifier(customer_identifier)
    if not customer:
        row["blocking_issues"].append(
            "customer_identifier 在 sys_business_part_m 中不存在。 / "
            "customer_identifier was not found in sys_business_part_m."
        )
        row["create"] = False
    else:
        customer_name = _sanitize_business_name(str(customer.get("bus_part_name") or "").strip())
        row["customer_code"] = str(customer.get("bus_part_code") or customer_identifier).strip()
        row["address_code"] = str(customer.get("address_code") or "").strip()
        row["address"] = str(customer.get("address") or "").strip()
        if not row["business_name"]:
            row["business_name"] = (
                f"{customer_name} {customer_identifier}".strip()
                if customer_name
                else customer_identifier
            )
        if not row["mobile_num"]:
            row["mobile_num"] = _normalize_mobile(str(customer.get("mobile_num") or ""))

    candidate_accounts = await get_beneficiary_account_candidates(
        customer_identifier,
        address_code=row["address_code"],
    )
    row["candidate_accounts"] = _merge_candidate_accounts(
        provided_account,
        candidate_accounts,
        available_lookup,
    )

    if provided_account and provided_account not in available_lookup:
        row["advisory_issues"].append(
            "Excel 中的 beneficiary_account 不在当前可用列表中。 / "
            "The beneficiary_account from Excel is not in the current available list."
        )

    if provided_account and provided_account in available_lookup:
        row["beneficiary_account"] = provided_account
        row["selection_hint"] = (
            "已采用 Excel 提供的 beneficiary_account，请确认。 / "
            "The beneficiary_account from Excel has been preselected; please review it."
        )
    elif len(row["candidate_accounts"]) == 1:
        row["beneficiary_account"] = row["candidate_accounts"][0]["account_no"]
        row["selection_hint"] = (
            "系统找到一个推荐 beneficiary_account，已自动选中，请确认。 / "
            "One recommended beneficiary_account was found and preselected; please review it."
        )
    elif row["candidate_accounts"]:
        row["selection_hint"] = (
            "系统找到多个候选 beneficiary_account，请手工选择。 / "
            "Multiple beneficiary_account candidates were found; please choose one."
        )
    else:
        row["selection_hint"] = (
            "未找到自动候选 beneficiary_account，请手工选择。 / "
            "No automatic beneficiary_account candidate was found; please choose one manually."
        )

    if not row["business_name"]:
        row["advisory_issues"].append(
            "business_name 未自动补全，创建前请确认。 / "
            "business_name was not auto-filled; review it before creation."
        )
    if not row["mobile_num"]:
        row["advisory_issues"].append(
            "mobile_num 未自动补全，请在创建前填写。 / "
            "mobile_num was not auto-filled; enter it before creation."
        )
    if not available_lookup:
        row["blocking_issues"].append(
            "系统未查询到可用 beneficiary_account。 / No available beneficiary_account was found."
        )
        row["create"] = False

    return row


async def _prepare_confirmation_rows(
    rows: list[tuple[int, dict[str, str]]],
    available_accounts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    available_lookup = _available_account_lookup(available_accounts)
    prepared_rows: list[dict[str, Any]] = []
    for row_num, record in rows:
        prepared_rows.append(await _prepare_confirmation_row(row_num, record, available_lookup))
    return prepared_rows


async def _create_virtual_account(
    client: httpx.AsyncClient,
    record: dict[str, str],
    api_key: str,
) -> tuple[int, dict[str, Any]]:
    return await create_virtual_account(_build_payload(record), api_key)


async def _process_row(
    client: httpx.AsyncClient,
    row_num: int,
    record: dict[str, str],
) -> dict[str, str]:
    result = {
        "row": str(row_num),
        "model": "business",
        "customer_identifier": record.get("customer_identifier", ""),
        "customer_code": record.get("customer_code", ""),
        "beneficiary_account": record.get("beneficiary_account", ""),
        "virtual_account_number": "",
        "status": "error",
        "message": "",
    }

    missing = _missing_fields(record)
    if missing:
        result["message"] = "缺少字段 / Missing fields: " + ", ".join(
            _FIELD_LABELS.get(field, field) for field in missing
        )
        return result

    customer_code = record["customer_code"]
    beneficiary_account = record["beneficiary_account"]

    existing_virtual_account = await find_existing_virtual_account(beneficiary_account, customer_code)
    if existing_virtual_account:
        result["status"] = "skipped"
        result["virtual_account_number"] = existing_virtual_account
        result["message"] = (
            "本地数据库中已存在相同客户和 beneficiary_account 的虚拟账户映射，已跳过。 / "
            "A virtual-account mapping already exists locally for this customer and beneficiary_account; skipped."
        )
        return result

    bank_info = await get_bank_info_by_account_no(beneficiary_account)
    if not bank_info:
        result["message"] = (
            "beneficiary_account 不在 sys_cash_bank 中，无法写入 sys_cash_bank_va。 / "
            "beneficiary_account does not exist in sys_cash_bank, so sys_cash_bank_va cannot be written."
        )
        return result

    api_key = SQUAD_API_KEY
    if USE_PRODUCTION:
        api_key = await get_squad_api_key_by_account_no(beneficiary_account) or ""
        if not api_key:
            result["message"] = (
                "正式环境中该 beneficiary_account 未配置 api_sk，无法创建虚拟账户。 / "
                "This beneficiary_account has no api_sk in production, so the virtual account cannot be created."
            )
            return result

    log(
        "[NEW_ACCOUNT] create request",
        f"row={row_num} customer={record['customer_identifier']} account={beneficiary_account}",
    )

    status_code, payload = await _create_virtual_account(client, record, api_key)
    squad_ok = 200 <= status_code < 300 and payload.get("success") is not False
    squad_message = _extract_message(payload)
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    virtual_account_number = str(data.get("virtual_account_number") or "").strip()

    if not squad_ok:
        result["message"] = f"Squad API 失败 / Squad API failed ({status_code})"
        if squad_message:
            result["message"] += f": {squad_message}"
        return result

    if not virtual_account_number:
        result["message"] = (
            "Squad 返回成功，但缺少 virtual_account_number。 / "
            "Squad returned success, but virtual_account_number is missing."
        )
        return result

    result["virtual_account_number"] = virtual_account_number

    db_ok, db_message = await insert_virtual_account(
        beneficiary_account,
        virtual_account_number,
        customer_code,
    )
    if not db_ok:
        result["status"] = "partial"
        result["message"] = (
            "Squad 已创建虚拟账户，但写入 sys_cash_bank_va 失败 / "
            "Squad created the virtual account, but writing sys_cash_bank_va failed: "
            + db_message
        )
        return result

    result["status"] = "success"
    result["message"] = (
        "创建成功，并已写入 sys_cash_bank_va。 / "
        "Created successfully and written into sys_cash_bank_va."
    )
    return result


def _summarize_results(results: list[dict[str, str]]) -> dict[str, int]:
    return {
        "success": sum(1 for item in results if item["status"] == "success"),
        "partial": sum(1 for item in results if item["status"] == "partial"),
        "error": sum(1 for item in results if item["status"] == "error"),
        "skipped": sum(1 for item in results if item["status"] == "skipped"),
    }


def _job_payload(job_id: str) -> dict[str, Any]:
    job = _IMPORT_JOBS[job_id]
    return {
        "job_id": job_id,
        "filename": job["filename"],
        "total": job["total"],
        "completed": job["completed"],
        "finished": job["finished"],
        "error": job["error"],
        "results": job["results"],
        "summary": _summarize_results(job["results"]),
    }


def _pending_payload(pending_id: str) -> dict[str, Any]:
    pending = _PENDING_CONFIRMATIONS[pending_id]
    return {
        "pending_id": pending_id,
        "filename": pending["filename"],
        "total": len(pending["rows"]),
        "rows": pending["rows"],
        "available_accounts": pending["available_accounts"],
    }


async def _run_import_job(job_id: str, rows: list[tuple[int, dict[str, str]]]):
    job = _IMPORT_JOBS[job_id]
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            for row_num, record in rows:
                try:
                    result = await _process_row(client, row_num, record)
                except Exception as exc:
                    log(f"[NEW_ACCOUNT] row {row_num} failed: {exc}")
                    result = {
                        "row": str(row_num),
                        "model": "business",
                        "customer_identifier": record.get("customer_identifier", ""),
                        "customer_code": record.get("customer_code", ""),
                        "beneficiary_account": record.get("beneficiary_account", ""),
                        "virtual_account_number": "",
                        "status": "error",
                        "message": f"处理异常 / Processing error: {exc}",
                    }
                job["results"].append(result)
                job["completed"] += 1
    except Exception as exc:
        job["error"] = str(exc)
        log(f"[NEW_ACCOUNT] import job failed: {job_id} -> {exc}")
    finally:
        job["finished"] = True


def _render_result_table(results: list[dict[str, str]]) -> str:
    if not results:
        return ""

    counts = _summarize_results(results)
    rows = []
    for item in results:
        css_class = f"status-{escape(item['status'])}"
        rows.append(
            "<tr>"
            f"<td>{escape(item['row'])}</td>"
            f"<td>{escape(item['customer_identifier'])}</td>"
            f"<td>{escape(item['beneficiary_account'])}</td>"
            f"<td>{escape(item['virtual_account_number'])}</td>"
            f'<td><span class="pill {css_class}">{escape(item["status"])}</span></td>'
            f"<td>{escape(item['message'])}</td>"
            "</tr>"
        )

    return f"""
    <section class="panel confirmation-panel">
      <div class="panel-title">导入结果 / Results</div>
      <div class="summary-grid">
        <div><strong>{len(results)}</strong><span>总行数 / Total</span></div>
        <div><strong>{counts["success"]}</strong><span>成功 / Success</span></div>
        <div><strong>{counts["partial"]}</strong><span>部分成功 / Partial</span></div>
        <div><strong>{counts["error"]}</strong><span>失败 / Failed</span></div>
        <div><strong>{counts["skipped"]}</strong><span>跳过 / Skipped</span></div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>行号 / Row</th>
              <th>customer_identifier</th>
              <th>beneficiary_account</th>
              <th>virtual_account_number</th>
              <th>状态 / Status</th>
              <th>说明 / Message</th>
            </tr>
          </thead>
          <tbody>{''.join(rows)}</tbody>
        </table>
      </div>
    </section>
    """


def _render_beneficiary_options(
    selected_account: str,
    available_accounts: list[dict[str, str]],
    candidate_accounts: list[dict[str, str]],
) -> str:
    selected_account = _normalize_account(selected_account)
    candidate_reason_map = {
        item["account_no"]: item.get("reason", "")
        for item in candidate_accounts
    }
    options = ['<option value="">请选择 beneficiary_account / Select beneficiary_account</option>']
    for item in available_accounts:
        account_no = _normalize_account(str(item.get("account_no") or ""))
        if not account_no:
            continue
        label = _account_option_label(item)
        reason = candidate_reason_map.get(account_no)
        if reason:
            label = f"{label} | Recommended / 推荐: {reason}"
        selected = " selected" if account_no == selected_account else ""
        options.append(f'<option value="{escape(account_no)}"{selected}>{escape(label)}</option>')
    return "".join(options)


def _render_confirmation_section(confirmation: dict[str, Any], pwd: str) -> str:
    pending_id = escape(confirmation["pending_id"])
    total = escape(str(confirmation["total"]))
    row_html: list[str] = []

    for index, row in enumerate(confirmation["rows"]):
        blocked = bool(row["blocking_issues"])
        checked = bool(row.get("create", True)) and not blocked
        checkbox_attrs = ""
        if checked:
            checkbox_attrs += " checked"
        if blocked:
            checkbox_attrs += " disabled"
        disabled_attr = " disabled" if blocked else ""
        business_name_value = escape(row["business_name"])
        mobile_num_value = escape(row["mobile_num"])
        customer_identifier = escape(row["customer_identifier"])
        customer_code = escape(row["customer_code"])
        bvn = escape(row["bvn"])
        address_code = escape(row["address_code"] or "-")
        address = escape(row["address"] or "-")
        beneficiary_options = _render_beneficiary_options(
            row["beneficiary_account"],
            confirmation["available_accounts"],
            row["candidate_accounts"],
        )

        note_lines: list[str] = []
        note_lines.extend(f'<div class="note error">{escape(item)}</div>' for item in row["blocking_issues"])
        note_lines.extend(f'<div class="note error">{escape(item)}</div>' for item in row["form_issues"])
        if row.get("selection_hint"):
            note_lines.append(f'<div class="note info">{escape(row["selection_hint"])}</div>')
        note_lines.extend(f'<div class="note warn">{escape(item)}</div>' for item in row["advisory_issues"])

        candidate_summary = "无自动候选，需手动选择。 / No automatic candidate; please choose manually."
        if row["candidate_accounts"]:
            candidate_summary = "<br>".join(
                escape(f'{item["account_no"]} ({item["reason"]})')
                for item in row["candidate_accounts"]
            )

        notes_html = "".join(note_lines) or '<span class="muted">无 / None</span>'
        row_no = escape(row["row"])

        row_html.append(
            f"""
            <tr>
              <td><input type="checkbox" name="create_row_{index}" value="1"{checkbox_attrs}></td>
              <td>{row_no}</td>
              <td>
                <div><strong>{customer_identifier}</strong></div>
                <div class="muted">{customer_code}</div>
              </td>
              <td><input type="text" name="business_name_{index}" value="{business_name_value}"{disabled_attr}></td>
              <td><input type="text" name="mobile_num_{index}" value="{mobile_num_value}"{disabled_attr}></td>
              <td>{bvn}</td>
              <td>
                <select name="beneficiary_account_{index}"{disabled_attr}>
                  {beneficiary_options}
                </select>
                <div class="candidate-text">{candidate_summary}</div>
              </td>
              <td>
                <div><span class="code">{address_code}</span></div>
                <div class="muted">{address}</div>
              </td>
              <td>{notes_html}</td>
            </tr>
            """
        )

    return f"""
    <section class="panel">
      <div class="panel-title">确认创建信息 / Review Before Creation</div>
      <div class="muted">
        文件解析成功，共 <span class="code">{total}</span> 行。请逐行确认
        <span class="code">business_name</span>、
        <span class="code">mobile_num</span> 和
        <span class="code">beneficiary_account</span>，再提交勾选行。
        / The file was parsed successfully. Review each row's
        <span class="code">business_name</span>,
        <span class="code">mobile_num</span> and
        <span class="code">beneficiary_account</span>, then submit the checked rows.
      </div>
      <form action="/new_account/confirm" method="post">
        <input type="hidden" name="pwd" value="{escape(pwd)}">
        <input type="hidden" name="pending_id" value="{pending_id}">
        <div class="table-wrap">
          <table class="confirm-table">
            <colgroup>
              <col style="width: 88px">
              <col style="width: 72px">
              <col style="width: 230px">
              <col style="width: 300px">
              <col style="width: 150px">
              <col style="width: 150px">
              <col style="width: 320px">
              <col style="width: 240px">
              <col style="width: 320px">
            </colgroup>
            <thead>
              <tr>
                <th>创建 / Create</th>
                <th>行号 / Row</th>
                <th>客户 / Customer</th>
                <th>business_name</th>
                <th>mobile_num</th>
                <th>bvn</th>
                <th>beneficiary_account</th>
                <th>地址信息 / Address</th>
                <th>说明 / Notes</th>
              </tr>
            </thead>
            <tbody>{''.join(row_html)}</tbody>
          </table>
        </div>
        <div class="actions">
          <button type="submit">确认并开始创建 / Confirm and Start</button>
        </div>
      </form>
    </section>
    """


def _render_page(
    pwd: str,
    message: str = "",
    message_kind: str = "info",
    results: list[dict[str, str]] | None = None,
    job_id: str = "",
    confirmation: dict[str, Any] | None = None,
) -> str:
    alert_html = ""
    if message:
        alert_html = f'<div class="alert {escape(message_kind)}">{escape(message)}</div>'

    result_html = _render_result_table(results or [])
    password_value = escape(pwd)
    job_id_value = escape(job_id)
    environment_name = "Production" if USE_PRODUCTION else "Sandbox"
    creation_notice = (
        "上传后会先进入确认步骤，确认 beneficiary_account 和必填信息后才会真正创建。 / "
        "After upload, the system enters a review step first; creation starts only after "
        "beneficiary_account and required fields are confirmed."
    )

    results_section_html = result_html
    if job_id:
        results_section_html = """
        <section class="panel">
          <div class="panel-title">导入结果 / Results</div>
          <div id="jobStatus" class="muted">任务已启动，等待首条结果... / Job started, waiting for the first result...</div>
          <div id="resultsContainer"></div>
        </section>
        """

    confirmation_html = _render_confirmation_section(confirmation, pwd) if confirmation else ""
    upload_hint = (
        "最少只需要两列："
        '<span class="code">customer_identifier</span> 和 '
        '<span class="code">bvn</span>。系统会从数据库补全客户信息，并在确认页统一确认或选择 '
        '<span class="code">beneficiary_account</span>。'
        " / The minimum input is two columns:"
        ' <span class="code">customer_identifier</span> and <span class="code">bvn</span>. '
        "The system hydrates customer data from the database and lets you confirm or choose "
        '<span class="code">beneficiary_account</span> on the review page.'
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Squad 虚拟账户创建 / Create Virtual Accounts</title>
  <style>
    :root {{
      --bg: #f2eee7;
      --paper: #fffdf9;
      --ink: #171411;
      --muted: #6b6157;
      --line: #d8cec2;
      --accent: #1d6f5f;
      --accent-soft: #dceee9;
      --warn: #b25b2a;
      --error: #ad2f2f;
      --shadow: 0 24px 50px rgba(32, 24, 14, 0.08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      color: var(--ink);
      background: linear-gradient(180deg, #f7f3ec 0%, var(--bg) 100%);
      font: 15px/1.6 "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    .page {{ max-width: 1680px; margin: 0 auto; padding: 32px 20px 48px; }}
    .hero, .panel {{
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: 22px;
      box-shadow: var(--shadow);
    }}
    .hero {{ padding: 28px; margin-bottom: 20px; }}
    h1 {{ margin: 0 0 8px; font-size: 34px; letter-spacing: .02em; }}
    .lead, .muted {{ color: var(--muted); }}
    .grid {{ display: grid; grid-template-columns: 1fr; gap: 20px; margin-top: 20px; }}
    .panel {{ padding: 22px; margin-bottom: 20px; }}
    .panel-title {{ font-size: 18px; font-weight: 700; margin-bottom: 12px; }}
    .alert {{
      margin: 0 0 20px;
      border-radius: 14px;
      padding: 14px 16px;
      border: 1px solid transparent;
    }}
    .alert.info {{ background: var(--accent-soft); border-color: rgba(29,111,95,.22); }}
    .alert.error {{ background: rgba(173,47,47,.08); border-color: rgba(173,47,47,.24); }}
    form {{ display: grid; gap: 12px; }}
    label {{ font-weight: 600; }}
    input[type="file"], input[type="text"], select {{
      width: 100%;
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 12px 14px;
      background: #fff;
      color: var(--ink);
    }}
    input[type="checkbox"] {{ width: 18px; height: 18px; }}
    button {{
      appearance: none;
      border: 0;
      border-radius: 999px;
      padding: 12px 18px;
      background: var(--accent);
      color: #fff;
      font-weight: 700;
      cursor: pointer;
      width: fit-content;
    }}
    .button-link {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border-radius: 999px;
      padding: 12px 18px;
      background: #efe7dc;
      color: var(--ink);
      font-weight: 700;
      text-decoration: none;
      border: 1px solid #e1d4c4;
    }}
    .actions {{ display: flex; justify-content: flex-end; margin-top: 8px; }}
    .code {{
      padding: 2px 8px;
      border-radius: 999px;
      background: #efe8dc;
      font-family: Consolas, monospace;
      font-size: 13px;
    }}
    table {{ width: 100%; border-collapse: collapse; min-width: 1080px; }}
    th, td {{
      border-bottom: 1px solid #ece2d6;
      text-align: left;
      padding: 12px 10px;
      vertical-align: top;
    }}
    th {{
      font-size: 13px;
      text-transform: uppercase;
      letter-spacing: .04em;
      color: var(--muted);
    }}
    .table-wrap {{ overflow: auto; }}
    .summary-grid {{
      display: grid;
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }}
    .summary-grid div {{
      background: #faf4ec;
      border: 1px solid #e8dccd;
      border-radius: 16px;
      padding: 14px;
    }}
    .summary-grid strong {{
      display: block;
      font-size: 22px;
      line-height: 1;
      margin-bottom: 6px;
    }}
    .summary-grid span {{ color: var(--muted); font-size: 13px; }}
    .pill {{
      display: inline-flex;
      align-items: center;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: .04em;
    }}
    .status-success {{ background: rgba(29,111,95,.12); color: var(--accent); }}
    .status-partial {{ background: rgba(178,91,42,.12); color: var(--warn); }}
    .status-error {{ background: rgba(173,47,47,.12); color: var(--error); }}
    .status-skipped {{ background: rgba(88,81,73,.12); color: #585149; }}
    .note {{
      border-radius: 12px;
      padding: 8px 10px;
      margin-bottom: 8px;
      border: 1px solid transparent;
      font-size: 13px;
    }}
    .note.info {{ background: rgba(29,111,95,.08); border-color: rgba(29,111,95,.18); }}
    .note.warn {{ background: rgba(178,91,42,.08); border-color: rgba(178,91,42,.2); }}
    .note.error {{ background: rgba(173,47,47,.08); border-color: rgba(173,47,47,.2); }}
    .candidate-text {{ margin-top: 8px; color: var(--muted); font-size: 13px; }}
    .confirmation-panel {{ padding-inline: 18px; }}
    .confirm-table {{ min-width: 1820px; table-layout: fixed; }}
    .confirm-table th, .confirm-table td {{ white-space: normal; word-break: break-word; }}
    .confirm-table input[type="text"], .confirm-table select {{ min-width: 0; }}
    .note, .candidate-text {{ white-space: normal; word-break: break-word; overflow-wrap: anywhere; }}
    .card-list {{ display: grid; gap: 12px; }}
    .card-list .mini {{
      padding: 14px;
      border-radius: 16px;
      border: 1px solid #e8dccd;
      background: #faf4ec;
    }}
    @media (max-width: 920px) {{
      .summary-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      h1 {{ font-size: 28px; }}
    }}
  </style>
</head>
<body>
  <div class="page">
    <section class="hero">
      <h1>Squad 虚拟账户创建 / Create Virtual Accounts</h1>
      <p class="lead">
        上传 Excel 或 CSV，先确认客户资料和 beneficiary_account，再调用 Squad business 虚拟账户接口，
        并把返回的 <span class="code">virtual_account_number</span> 写入
        <span class="code">sys_cash_bank_va</span>。
        / Upload Excel or CSV, review customer details and beneficiary_account first, then create
        Squad business virtual accounts and write the returned
        <span class="code">virtual_account_number</span> into <span class="code">sys_cash_bank_va</span>.
      </p>
      <p class="muted">当前环境 / Environment: <span class="code">{environment_name}</span>。{escape(creation_notice)}</p>
    </section>
    {alert_html}
    <div class="grid">
      <section class="panel">
        <div class="panel-title">上传文件 / Upload File</div>
        <form action="/new_account/upload" method="post" enctype="multipart/form-data">
          <input type="hidden" name="pwd" value="{password_value}">
          <div>
            <label for="file">Excel / CSV 文件 / Excel / CSV File</label>
            <input id="file" type="file" name="file" accept=".xlsx,.xlsm,.csv" required>
          </div>
          <div class="muted">{upload_hint} 单次最多处理 <span class="code">{NEW_ACCOUNT_MAX_ROWS}</span> 行。 / Up to <span class="code">{NEW_ACCOUNT_MAX_ROWS}</span> rows per upload.</div>
          <div class="actions" style="justify-content:flex-start; gap:12px;">
            <button type="submit">上传并进入确认 / Upload and Review</button>
            <a href="/new_account/template.csv?pwd={password_value}" class="button-link">下载模板 CSV / Download Template CSV</a>
            <a href="/accounts?pwd={password_value}" class="button-link">查看现有虚拟账户 / View Existing Accounts</a>
          </div>
        </form>
      </section>
      <section class="panel">
        <div class="panel-title">字段说明 / Column Guide</div>
        <div class="card-list">
          <div class="mini"><strong>customer_identifier</strong><br>客户编码，例如 <span class="code">SOK0001</span>。必填。 / Customer code, for example <span class="code">SOK0001</span>. Required.</div>
          <div class="mini"><strong>bvn</strong><br>企业虚拟账户创建接口要求的 BVN。必填。 / BVN required by the business virtual account API. Required.</div>
          <div class="mini"><strong>beneficiary_account</strong><br>可选。如果文件中已给出，会在确认页预选；如果未给出，系统会尝试推荐并允许手工选择。 / Optional. If provided, it is preselected on the review page; otherwise the system tries to recommend one and still lets you choose manually.</div>
          <div class="mini"><strong>mobile_num</strong> / <strong>business_name</strong><br>可选。如果数据库无法补全，可在确认页手工填写。 / Optional. If the database cannot hydrate them, you can fill them in on the review page.</div>
          <div class="mini"><strong>模板说明 / Template Note</strong><br>下载的 CSV 模板只有最小必填两列，也可以直接上传。 / The downloadable CSV template contains only the minimum required two columns and can be uploaded directly.</div>
        </div>
      </section>
      {confirmation_html}
      {results_section_html}
    </div>
  </div>
  <script>
    const importJobId = '{job_id_value}';
    const importPwd = '{password_value}';

    function escapeHtml(value) {{
      return String(value == null ? '' : value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }}

    function renderImportResults(payload) {{
      const statusTarget = document.getElementById('jobStatus');
      const container = document.getElementById('resultsContainer');
      if (!statusTarget || !container) {{
        return;
      }}

      const summary = payload.summary || {{ success: 0, partial: 0, error: 0, skipped: 0 }};
      const results = payload.results || [];
      const rows = results.map(function(item) {{
        return '<tr>'
          + '<td>' + escapeHtml(item.row) + '</td>'
          + '<td>' + escapeHtml(item.customer_identifier) + '</td>'
          + '<td>' + escapeHtml(item.beneficiary_account) + '</td>'
          + '<td>' + escapeHtml(item.virtual_account_number) + '</td>'
          + '<td><span class="pill status-' + escapeHtml(item.status) + '">' + escapeHtml(item.status) + '</span></td>'
          + '<td>' + escapeHtml(item.message) + '</td>'
          + '</tr>';
      }}).join('');

      let statusText = '已完成 / Completed ' + payload.completed + ' / ' + payload.total;
      if (payload.finished) {{
        if (payload.error) {{
          statusText = '任务结束，但存在异常 / Job ended with error: ' + payload.error;
        }} else {{
          statusText = '任务完成 / Job completed, processed ' + payload.total + ' rows.';
        }}
      }}
      statusTarget.textContent = statusText;

      container.innerHTML = ''
        + '<div class="summary-grid">'
        +   '<div><strong>' + payload.total + '</strong><span>总行数 / Total</span></div>'
        +   '<div><strong>' + summary.success + '</strong><span>成功 / Success</span></div>'
        +   '<div><strong>' + summary.partial + '</strong><span>部分成功 / Partial</span></div>'
        +   '<div><strong>' + summary.error + '</strong><span>失败 / Failed</span></div>'
        +   '<div><strong>' + summary.skipped + '</strong><span>跳过 / Skipped</span></div>'
        + '</div>'
        + '<div class="table-wrap">'
        +   '<table>'
        +     '<thead>'
        +       '<tr>'
        +         '<th>行号 / Row</th>'
        +         '<th>customer_identifier</th>'
        +         '<th>beneficiary_account</th>'
        +         '<th>virtual_account_number</th>'
        +         '<th>状态 / Status</th>'
        +         '<th>说明 / Message</th>'
        +       '</tr>'
        +     '</thead>'
        +     '<tbody>' + rows + '</tbody>'
        +   '</table>'
        + '</div>';
    }}

    async function pollImportProgress() {{
      if (!importJobId) {{
        return;
      }}
      try {{
        const response = await fetch('/new_account/progress?pwd=' + encodeURIComponent(importPwd) + '&job_id=' + encodeURIComponent(importJobId));
        const payload = await response.json();
        renderImportResults(payload);
        if (!payload.finished) {{
          window.setTimeout(pollImportProgress, 1500);
        }}
      }} catch (error) {{
        const statusTarget = document.getElementById('jobStatus');
        if (statusTarget) {{
          statusTarget.textContent = '获取进度失败 / Failed to fetch progress: ' + error;
        }}
        window.setTimeout(pollImportProgress, 3000);
      }}
    }}

    if (importJobId) {{
      pollImportProgress();
    }}
  </script>
</body>
</html>"""


def _render_accounts_page(
    pwd: str,
    rows: list[dict[str, Any]],
    keyword: str = "",
    limit: int = 300,
) -> str:
    password_value = escape(pwd)
    keyword_value = escape(keyword)
    row_html: list[str] = []

    for item in rows:
        customer_name = _sanitize_business_name(str(item.get("bus_part_name") or ""))
        customer_code = escape(str(item.get("customer_code") or ""))
        virtual_account = escape(str(item.get("virtual_account") or ""))
        beneficiary_account = escape(str(item.get("beneficiary_account") or ""))
        open_bank = escape(str(item.get("open_bank") or "-"))
        subject_code = escape(str(item.get("subject_code") or ""))
        subject_name = escape(str(item.get("subject_name") or ""))
        address_code = escape(str(item.get("address_code") or "-"))
        address = escape(str(item.get("address") or "-"))
        enabled = bool(item.get("enabled"))
        enabled_label = "Enabled" if enabled else "Disabled"
        enabled_class = "status-success" if enabled else "status-error"

        row_html.append(
            f"""
            <tr>
              <td>{escape(str(item.get("id") or ""))}</td>
              <td><span class="code">{virtual_account}</span></td>
              <td>
                <div><strong>{customer_code}</strong></div>
                <div class="muted">{escape(customer_name or '-')}</div>
              </td>
              <td>
                <div><span class="code">{beneficiary_account or '-'}</span></div>
                <div class="muted">{open_bank}</div>
              </td>
              <td>
                <div><strong>{subject_code or '-'}</strong></div>
                <div class="muted">{subject_name or '-'}</div>
              </td>
              <td>
                <div><span class="code">{address_code}</span></div>
                <div class="muted">{address}</div>
              </td>
              <td><span class="pill {enabled_class}">{enabled_label}</span></td>
            </tr>
            """
        )

    rows_html = "".join(row_html)
    if not rows_html:
        rows_html = (
            '<tr><td colspan="7" class="muted">'
            "未找到匹配的虚拟账户记录。 / No matching virtual-account records were found."
            "</td></tr>"
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>虚拟账户列表 / Virtual Accounts</title>
  <style>
    :root {{
      --bg: #f2eee7;
      --paper: #fffdf9;
      --ink: #171411;
      --muted: #6b6157;
      --line: #d8cec2;
      --accent: #1d6f5f;
      --accent-soft: #dceee9;
      --error: #ad2f2f;
      --shadow: 0 24px 50px rgba(32, 24, 14, 0.08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      color: var(--ink);
      background: linear-gradient(180deg, #f7f3ec 0%, var(--bg) 100%);
      font: 15px/1.6 "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    .page {{ max-width: 1680px; margin: 0 auto; padding: 32px 20px 48px; }}
    .hero, .panel {{
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: 22px;
      box-shadow: var(--shadow);
    }}
    .hero {{ padding: 28px; margin-bottom: 20px; }}
    .panel {{ padding: 22px; }}
    h1 {{ margin: 0 0 8px; font-size: 34px; letter-spacing: .02em; }}
    .muted {{ color: var(--muted); }}
    .toolbar {{ display: flex; gap: 12px; flex-wrap: wrap; margin-top: 16px; }}
    form {{ display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }}
    input[type="text"] {{
      min-width: 320px;
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 12px 14px;
      background: #fff;
      color: var(--ink);
    }}
    button, .button-link {{
      appearance: none;
      border: 0;
      border-radius: 999px;
      padding: 12px 18px;
      font-weight: 700;
      text-decoration: none;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }}
    button {{ background: var(--accent); color: #fff; cursor: pointer; }}
    .button-link {{ background: #efe7dc; color: var(--ink); border: 1px solid #e1d4c4; }}
    .code {{
      padding: 2px 8px;
      border-radius: 999px;
      background: #efe8dc;
      font-family: Consolas, monospace;
      font-size: 13px;
    }}
    .pill {{
      display: inline-flex;
      align-items: center;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: .04em;
    }}
    .status-success {{ background: rgba(29,111,95,.12); color: var(--accent); }}
    .status-error {{ background: rgba(173,47,47,.12); color: var(--error); }}
    .table-wrap {{ overflow: auto; margin-top: 18px; }}
    table {{ width: 100%; border-collapse: collapse; min-width: 1420px; table-layout: fixed; }}
    th, td {{
      border-bottom: 1px solid #ece2d6;
      text-align: left;
      padding: 12px 10px;
      vertical-align: top;
      white-space: normal;
      word-break: break-word;
    }}
    th {{
      font-size: 13px;
      text-transform: uppercase;
      letter-spacing: .04em;
      color: var(--muted);
    }}
  </style>
</head>
<body>
  <div class="page">
    <section class="hero">
      <h1>现有虚拟账户 / Existing Virtual Accounts</h1>
      <p class="muted">
        查看当前系统中的虚拟账户映射，可按虚拟账号、客户编码、客户名称、beneficiary_account 或 subject_code 搜索。
        / View current virtual-account mappings. Search by virtual account, customer code, customer name,
        beneficiary_account or subject_code.
      </p>
      <div class="toolbar">
        <form action="/accounts" method="get">
          <input type="hidden" name="pwd" value="{password_value}">
          <input type="text" name="q" value="{keyword_value}" placeholder="搜索 virtual_account / customer / beneficiary_account">
          <button type="submit">搜索 / Search</button>
        </form>
        <a href="/accounts?pwd={password_value}" class="button-link">清空搜索 / Clear</a>
        <a href="/new_account?pwd={password_value}" class="button-link">返回创建页 / Back to Creation</a>
      </div>
      <p class="muted">当前显示最近 <span class="code">{limit}</span> 条记录。 / Showing the latest <span class="code">{limit}</span> records.</p>
    </section>
    <section class="panel">
      <div class="table-wrap">
        <table>
          <colgroup>
            <col style="width: 70px">
            <col style="width: 160px">
            <col style="width: 270px">
            <col style="width: 220px">
            <col style="width: 220px">
            <col style="width: 280px">
            <col style="width: 120px">
          </colgroup>
          <thead>
            <tr>
              <th>ID</th>
              <th>virtual_account</th>
              <th>客户 / Customer</th>
              <th>beneficiary_account</th>
              <th>subject</th>
              <th>地址 / Address</th>
              <th>状态 / Status</th>
            </tr>
          </thead>
          <tbody>{rows_html}</tbody>
        </table>
      </div>
    </section>
  </div>
</body>
</html>"""


def _render_unauthorized_page() -> str:
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Unauthorized</title>
  <style>
    body {
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      background: linear-gradient(180deg, #f7f3ec 0%, #efe7dc 100%);
      color: #171411;
      font: 16px/1.6 "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }
    .card {
      width: min(560px, calc(100vw - 32px));
      background: rgba(255, 252, 247, .92);
      border: 1px solid #d8cec2;
      border-radius: 24px;
      padding: 28px;
      box-shadow: 0 24px 50px rgba(32, 24, 14, 0.08);
    }
    h1 { margin-top: 0; }
    code {
      background: #efe8dc;
      border-radius: 999px;
      padding: 2px 8px;
      font-family: Consolas, "Courier New", monospace;
    }
  </style>
</head>
<body>
  <section class="card">
    <h1>访问受限 / Unauthorized</h1>
    <p>请使用正确的密码访问该页面。 / Use the correct password to access this page.</p>
    <p>示例 / Example: <code>/new_account?pwd=******</code></p>
  </section>
</body>
</html>"""


def _is_authorized(pwd: str) -> bool:
    return pwd == NEW_ACCOUNT_PASSWORD


@router.get("/new_account", response_class=HTMLResponse)
async def new_account_page(
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    return HTMLResponse(_render_page(pwd=pwd))


@router.get("/accounts", response_class=HTMLResponse)
async def accounts_page(
    pwd: str = Query("", include_in_schema=False),
    q: str = Query(""),
    limit: int = Query(300, ge=1, le=1000),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    rows = await list_virtual_accounts(keyword=q, limit=limit)
    return HTMLResponse(_render_accounts_page(pwd=pwd, rows=rows, keyword=q, limit=limit))


@router.get("/new_account/template.csv")
async def download_new_account_template(
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"success": False, "message": "Unauthorized", "data": {}}, status_code=401)

    return Response(
        content=_TEMPLATE_CSV,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=new_account_template.csv"},
    )


@router.get("/new_account/progress")
async def get_import_progress(
    job_id: str,
    pwd: str = Query("", include_in_schema=False),
):
    if not _is_authorized(pwd):
        return JSONResponse({"success": False, "message": "Unauthorized", "data": {}}, status_code=401)
    if job_id not in _IMPORT_JOBS:
        return JSONResponse({"success": False, "message": "Job not found", "data": {}}, status_code=404)
    return JSONResponse(_job_payload(job_id))


@router.post("/new_account/upload", response_class=HTMLResponse)
async def upload_new_accounts(
    pwd: str = Form(""),
    file: UploadFile = File(...),
):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    filename = (file.filename or "").lower()
    if not filename.endswith((".xlsx", ".xlsm", ".csv")):
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                message="只支持 .xlsx、.xlsm 或 .csv 文件。 / Only .xlsx, .xlsm or .csv files are supported.",
                message_kind="error",
            ),
            status_code=400,
        )

    file_bytes = await file.read()
    if not file_bytes:
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                message="上传文件为空。 / The uploaded file is empty.",
                message_kind="error",
            ),
            status_code=400,
        )

    try:
        if filename.endswith(".csv"):
            rows = _parse_csv(file_bytes)
        else:
            rows = _parse_excel(file_bytes)
    except Exception as exc:
        log(f"[NEW_ACCOUNT] file parse failed: {exc}")
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                message=f"文件解析失败 / File parse failed: {exc}",
                message_kind="error",
            ),
            status_code=400,
        )

    available_accounts = await get_available_beneficiary_accounts()
    if not available_accounts:
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                message=(
                    "系统未查询到可用 beneficiary_account，无法进入确认步骤。 / "
                    "No available beneficiary_account was found, so the review step cannot continue."
                ),
                message_kind="error",
            ),
            status_code=500,
        )

    confirmation_rows = await _prepare_confirmation_rows(rows, available_accounts)
    pending_id = uuid4().hex
    _PENDING_CONFIRMATIONS[pending_id] = {
        "filename": file.filename or "",
        "available_accounts": available_accounts,
        "rows": confirmation_rows,
    }

    return HTMLResponse(
        _render_page(
            pwd=pwd,
            message=(
                f"文件上传成功，共 {len(rows)} 行，请先确认资料后再开始创建。 / "
                f"File uploaded successfully with {len(rows)} rows; review the data before creation."
            ),
            message_kind="info",
            confirmation=_pending_payload(pending_id),
        )
    )


@router.post("/new_account/confirm", response_class=HTMLResponse)
async def confirm_new_accounts(
    request: Request,
):
    form = await request.form()
    pwd = str(form.get("pwd") or "")
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized_page(), status_code=401)

    pending_id = str(form.get("pending_id") or "")
    if pending_id not in _PENDING_CONFIRMATIONS:
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                message="确认任务不存在或已失效，请重新上传文件。 / Review task not found or expired; upload the file again.",
                message_kind="error",
            ),
            status_code=404,
        )

    pending = _PENDING_CONFIRMATIONS[pending_id]
    available_lookup = _available_account_lookup(pending["available_accounts"])
    selected_rows: list[tuple[int, dict[str, str]]] = []
    has_checked_row = False
    has_errors = False

    for index, row in enumerate(pending["rows"]):
        row["form_issues"] = []
        row["business_name"] = str(form.get(f"business_name_{index}") or row["business_name"]).strip()
        row["mobile_num"] = _normalize_mobile(str(form.get(f"mobile_num_{index}") or row["mobile_num"]))
        row["beneficiary_account"] = _normalize_account(
            str(form.get(f"beneficiary_account_{index}") or row["beneficiary_account"])
        )

        create_row = str(form.get(f"create_row_{index}") or "") == "1"
        if row["blocking_issues"]:
            row["create"] = False
            continue

        row["create"] = create_row
        if not create_row:
            continue

        has_checked_row = True
        if not row["business_name"]:
            row["form_issues"].append("business_name 不能为空。 / business_name is required.")
        if not row["mobile_num"]:
            row["form_issues"].append("mobile_num 不能为空。 / mobile_num is required.")
        if not row["beneficiary_account"]:
            row["form_issues"].append("请选择 beneficiary_account。 / Please select beneficiary_account.")
        elif row["beneficiary_account"] not in available_lookup:
            row["form_issues"].append(
                "beneficiary_account 不在当前可用列表中。 / beneficiary_account is not in the current available list."
            )

        if row["form_issues"]:
            has_errors = True
            continue

        selected_rows.append(
            (
                int(row["row"]),
                {
                    "customer_identifier": row["customer_identifier"],
                    "customer_code": row["customer_code"],
                    "business_name": row["business_name"],
                    "mobile_num": row["mobile_num"],
                    "bvn": row["bvn"],
                    "beneficiary_account": row["beneficiary_account"],
                },
            )
        )

    if not has_checked_row:
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                message="请至少勾选一行需要创建的数据。 / Select at least one row to create.",
                message_kind="error",
                confirmation=_pending_payload(pending_id),
            ),
            status_code=400,
        )

    if has_errors:
        return HTMLResponse(
            _render_page(
                pwd=pwd,
                message="确认信息未通过校验，请修正后重新提交。 / Validation failed on the review page; fix the issues and submit again.",
                message_kind="error",
                confirmation=_pending_payload(pending_id),
            ),
            status_code=400,
        )

    job_id = uuid4().hex
    _IMPORT_JOBS[job_id] = {
        "filename": pending["filename"],
        "total": len(selected_rows),
        "completed": 0,
        "finished": False,
        "error": "",
        "results": [],
    }
    _PENDING_CONFIRMATIONS.pop(pending_id, None)
    asyncio.create_task(_run_import_job(job_id, selected_rows))

    return HTMLResponse(
        _render_page(
            pwd=pwd,
            message=(
                f"确认成功，已启动创建任务，共 {len(selected_rows)} 行。 / "
                f"Review confirmed and creation started for {len(selected_rows)} rows."
            ),
            message_kind="info",
            job_id=job_id,
        )
    )
