# -*- coding: utf-8 -*-
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from demo_data import build_demo_state
from logger import log

STATE: dict[str, Any] = build_demo_state()
STATEMENT_COMPANY_MAX_LEN = 50


def _normalize_spaces(value: str) -> str:
    return " ".join((value or "").strip().split())


def _fit_text(value: str, limit: int) -> str:
    value = _normalize_spaces(value)
    if len(value) <= limit:
        return value
    return value[:limit].rstrip()


def _to_decimal(value: Any, default: str = "0") -> Decimal:
    text = str(value or "").strip()
    if not text:
        return Decimal(default)
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return Decimal(default)


def _parse_business_date(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return datetime.now().strftime("%Y-%m-%d") + " 00:00:00"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.strftime("%Y-%m-%d") + " 00:00:00"
    except ValueError:
        date_part = raw.split("T", 1)[0].split(" ", 1)[0]
        return f"{date_part} 00:00:00"


def _normalize_company_name(sender_name: str, remarks_text: str) -> str:
    text = _normalize_spaces(sender_name)
    remarks_text = _normalize_spaces(remarks_text)

    if text and len(text) <= STATEMENT_COMPANY_MAX_LEN:
        return text

    candidates: list[str] = []
    for marker in ("-ACCESS-", "-WEMA-", "-PALMPAY-", "-OPAY-", "-MONIEPOINT-"):
        if marker in text:
            candidates.append(text.rsplit(marker, 1)[-1])

    if "-" in text:
        candidates.extend(part for part in text.split("-") if part.strip())

    if remarks_text:
        if "|" in remarks_text:
            candidates.append(remarks_text.split("|", 1)[0])
        candidates.extend(part for part in remarks_text.split("-") if part.strip())

    cleaned: list[str] = []
    for candidate in candidates:
        candidate = candidate.split("|", 1)[0]
        candidate = _normalize_spaces(candidate)
        candidate = re.sub(r"\s*\[[^\]]+\]\s*$", "", candidate).strip()
        candidate = re.sub(r"^\d+", "", candidate).strip(" -|")
        if candidate:
            cleaned.append(candidate)

    for candidate in reversed(cleaned):
        if 2 <= len(candidate) <= STATEMENT_COMPANY_MAX_LEN:
            return candidate

    for candidate in reversed(cleaned):
        if len(candidate) > 2:
            return _fit_text(candidate, STATEMENT_COMPANY_MAX_LEN)

    fallback = text or remarks_text or "UNKNOWN"
    return _fit_text(fallback, STATEMENT_COMPANY_MAX_LEN)


def _find_bank_by_business_key(business_key: str) -> dict[str, Any] | None:
    for bank in STATE["banks"]:
        if bank["business_key"] == business_key:
            return bank
    return None


def _find_bank_by_account_no(account_no: str) -> dict[str, Any] | None:
    for bank in STATE["banks"]:
        if bank["account_no"] == account_no:
            return bank
    return None


def _find_customer(customer_code: str) -> dict[str, Any] | None:
    for customer in STATE["customers"]:
        if customer["bus_part_code"] == customer_code:
            return customer
    return None


async def init_db_pool():
    STATE.clear()
    STATE.update(build_demo_state())
    log("[INFO] showcase data store initialized")


async def close_db_pool():
    log("[INFO] showcase data store closed")


async def reference_exists(reference: str) -> bool:
    return any(item["reference"] == reference for item in STATE["statements"])


async def get_squad_api_key_by_virtual_account(virtual_account: str) -> str | None:
    mapping = next(
        (item for item in STATE["virtual_accounts"] if item["virtual_account"] == virtual_account),
        None,
    )
    if not mapping:
        return None
    bank = _find_bank_by_business_key(mapping["business_key"])
    api_key = str((bank or {}).get("api_sk") or "").strip()
    return api_key or None


async def get_squad_api_key_by_account_no(account_no: str) -> str | None:
    bank = _find_bank_by_account_no(account_no)
    if not bank or int(bank.get("enabled") or 0) != 1:
        return None
    api_key = str(bank.get("api_sk") or "").strip()
    return api_key or None


async def get_squad_api_key_by_customer_identifier(
    customer_identifier: str,
    beneficiary_account: str = "",
) -> str | None:
    if not customer_identifier:
        return None

    api_keys: list[str] = []
    for mapping in STATE["virtual_accounts"]:
        if mapping["customer_code"] != customer_identifier:
            continue
        bank = _find_bank_by_business_key(mapping["business_key"])
        if not bank or int(bank.get("enabled") or 0) != 1:
            continue
        if beneficiary_account and bank["account_no"] != beneficiary_account:
            continue
        api_key = str(bank.get("api_sk") or "").strip()
        if api_key and api_key not in api_keys:
            api_keys.append(api_key)

    if len(api_keys) == 1:
        return api_keys[0]
    if len(api_keys) > 1:
        log(
            f"[WARN] customer_identifier={customer_identifier} matched multiple Squad API keys, "
            f"beneficiary_account={beneficiary_account or '<empty>'}"
        )
    return None


async def resolve_squad_api_key(
    *,
    beneficiary_account: str = "",
    virtual_account: str = "",
    customer_identifier: str = "",
) -> str | None:
    if beneficiary_account:
        api_key = await get_squad_api_key_by_account_no(beneficiary_account)
        if api_key:
            return api_key

    if virtual_account:
        api_key = await get_squad_api_key_by_virtual_account(virtual_account)
        if api_key:
            return api_key

    if customer_identifier:
        return await get_squad_api_key_by_customer_identifier(
            customer_identifier,
            beneficiary_account=beneficiary_account,
        )

    return None


async def get_all_squad_api_keys() -> list[str]:
    keys: list[str] = []
    for mapping in STATE["virtual_accounts"]:
        bank = _find_bank_by_business_key(mapping["business_key"])
        api_key = str((bank or {}).get("api_sk") or "").strip()
        if bank and int(bank.get("enabled") or 0) == 1 and api_key and api_key not in keys:
            keys.append(api_key)
    return keys


async def insert_statement(payload: dict) -> tuple[bool, Any]:
    transaction_date = _parse_business_date(payload.get("transaction_date", ""))
    value_date = _parse_business_date(payload.get("merchant_settlement_date", "") or transaction_date)
    customer_code = str(payload.get("customer_identifier") or "").strip()
    sender_name = str(payload.get("sender_name") or "").strip()
    bank_account = str(payload.get("virtual_account_number") or "").strip()
    amount = _to_decimal(payload.get("principal_amount", 0))
    indicator = str(payload.get("transaction_indicator") or "C").strip().upper()
    deposits = amount if indicator == "C" else Decimal("0")
    withdrawal = amount if indicator == "D" else Decimal("0")
    fee_charged = _to_decimal(payload.get("fee_charged", 0))
    remarks = str(payload.get("remarks") or "").strip()
    channel = str(payload.get("channel") or "").strip()
    reference = str(payload.get("transaction_reference") or "").strip()
    currency = str(payload.get("currency") or "NGN").strip() or "NGN"

    if channel:
        remarks = f"{remarks} | 付款方式: {channel}" if remarks else f"付款方式: {channel}"
    if fee_charged > 0:
        remarks = f"{remarks} | 手续费: {fee_charged}" if remarks else f"手续费: {fee_charged}"

    company_name = _normalize_company_name(sender_name, remarks)

    statement_id = STATE["next_statement_id"]
    STATE["next_statement_id"] += 1
    statement = {
        "id": statement_id,
        "transaction_date": transaction_date,
        "value_date": value_date,
        "bank": "058",
        "bank_account": bank_account,
        "deposits": str(deposits),
        "withdrawal": str(withdrawal),
        "transaction_remarks": remarks,
        "reference": reference,
        "currency_name": currency,
        "account_balance": "0",
        "is_ts": 0,
        "email_address": "",
        "company": company_name,
        "customer_code": customer_code,
        "transaction_type": str(payload.get("transaction_type") or "").strip(),
    }
    STATE["statements"].append(statement)
    log(f"[INFO] demo statement inserted: id={statement_id} reference={reference or '<empty>'}")
    return True, statement_id


async def fetch_statement(statement_id: int) -> dict | None:
    item = next((row for row in STATE["statements"] if row["id"] == statement_id), None)
    return deepcopy(item) if item else None


async def update_is_ts(statement_id: int):
    for item in STATE["statements"]:
        if item["id"] == statement_id:
            item["is_ts"] = 1
            return


async def get_customer_info(customer_code: str) -> dict | None:
    customer = _find_customer(customer_code)
    if not customer:
        return None
    return {
        "bus_part_name": customer["bus_part_name"],
        "address_code": customer.get("address_code", ""),
        "address": customer.get("address", ""),
    }


async def get_exchange_rate(currency_code: str) -> float:
    return float(STATE["exchange_rates"].get((currency_code or "NGN").upper(), 1.0))


async def get_subject_code_by_virtual_account(virtual_account: str) -> str | None:
    mapping = next(
        (item for item in STATE["virtual_accounts"] if item["virtual_account"] == virtual_account),
        None,
    )
    return str((mapping or {}).get("subject_code") or "").strip() or None


async def get_bank_mapping_by_virtual_account(virtual_account: str) -> dict | None:
    mapping = next(
        (item for item in STATE["virtual_accounts"] if item["virtual_account"] == virtual_account),
        None,
    )
    if not mapping:
        return None
    bank = _find_bank_by_business_key(mapping["business_key"])
    if not bank:
        return None
    return {
        "subject_code": str(bank.get("subject_code") or "").strip(),
        "subject_name": str(bank.get("remark") or "").strip(),
        "real_bank_account": str(bank.get("account_no") or "").strip(),
        "real_bank_name": str(bank.get("open_bank") or "").strip(),
    }


async def get_subject_name(subject_code: str) -> str:
    for bank in STATE["banks"]:
        if bank["subject_code"] == subject_code:
            return str(bank.get("remark") or "").strip()
    return ""


async def get_bank_info_by_account_no(account_no: str) -> dict | None:
    bank = _find_bank_by_account_no(account_no)
    return deepcopy(bank) if bank else None


async def find_existing_virtual_account(account_no: str, customer_code: str) -> str | None:
    if not account_no or not customer_code:
        return None
    bank = _find_bank_by_account_no(account_no)
    if not bank:
        return None
    mapping = next(
        (
            item
            for item in STATE["virtual_accounts"]
            if item["business_key"] == bank["business_key"] and item["customer_code"] == customer_code
        ),
        None,
    )
    return str((mapping or {}).get("virtual_account") or "").strip() or None


async def get_all_bank_accounts() -> list[dict]:
    return [deepcopy(item) for item in STATE["banks"]]


async def get_available_beneficiary_accounts() -> list[dict]:
    return [
        deepcopy(bank)
        for bank in STATE["banks"]
        if int(bank.get("enabled") or 0) == 1 and str(bank.get("api_sk") or "").strip()
    ]


async def list_virtual_accounts(keyword: str = "", limit: int = 300) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    keyword = str(keyword or "").strip().lower()
    safe_limit = max(1, min(int(limit or 300), 1000))

    for mapping in sorted(STATE["virtual_accounts"], key=lambda item: item["id"], reverse=True):
        bank = _find_bank_by_business_key(mapping["business_key"])
        customer = _find_customer(mapping["customer_code"])
        row = {
            "id": mapping["id"],
            "virtual_account": mapping["virtual_account"],
            "customer_code": mapping["customer_code"],
            "subject_code": mapping.get("subject_code") or (bank or {}).get("subject_code", ""),
            "bus_part_name": (customer or {}).get("bus_part_name", ""),
            "address_code": (customer or {}).get("address_code", ""),
            "address": (customer or {}).get("address", ""),
            "beneficiary_account": (bank or {}).get("account_no", ""),
            "open_bank": (bank or {}).get("open_bank", ""),
            "subject_name": (bank or {}).get("remark", ""),
            "enabled": int((bank or {}).get("enabled", 0)),
        }
        if keyword:
            haystack = " ".join(str(value or "") for value in row.values()).lower()
            if keyword not in haystack:
                continue
        rows.append(row)
        if len(rows) >= safe_limit:
            break
    return rows


async def get_customer_by_identifier(customer_identifier: str) -> dict | None:
    customer = _find_customer(customer_identifier)
    if not customer:
        return None
    return deepcopy(customer)


async def get_beneficiary_account_candidates(
    customer_identifier: str,
    address_code: str = "",
) -> list[dict[str, str]]:
    if not customer_identifier:
        return []

    candidates: dict[str, dict[str, Any]] = {}
    prefix = customer_identifier[:3].upper()
    address_code = (address_code or "").strip().upper()

    def merge(account_no: str, source: str, reason: str, priority: int):
        if not account_no:
            return
        bank = _find_bank_by_account_no(account_no)
        if not bank or int(bank.get("enabled") or 0) != 1 or not str(bank.get("api_sk") or "").strip():
            return
        item = candidates.setdefault(
            account_no,
            {"account_no": account_no, "source": source, "priority": priority, "reasons": []},
        )
        item["priority"] = min(item["priority"], priority)
        if item["priority"] == priority:
            item["source"] = source
        if reason and reason not in item["reasons"]:
            item["reasons"].append(reason)

    for mapping in STATE["virtual_accounts"]:
        if mapping["customer_code"] == customer_identifier:
            bank = _find_bank_by_business_key(mapping["business_key"])
            if bank:
                merge(bank["account_no"], "customer_history", "客户历史映射", 1)

    if address_code:
        for mapping in STATE["virtual_accounts"]:
            customer = _find_customer(mapping["customer_code"])
            if not customer or (customer.get("address_code") or "").upper() != address_code:
                continue
            bank = _find_bank_by_business_key(mapping["business_key"])
            if bank:
                merge(bank["account_no"], "address_code", f"address_code={address_code}", 2)

    if prefix:
        for mapping in STATE["virtual_accounts"]:
            if not mapping["customer_code"].startswith(prefix):
                continue
            bank = _find_bank_by_business_key(mapping["business_key"])
            if bank:
                merge(bank["account_no"], "prefix", f"prefix={prefix}", 3)

    ordered = sorted(candidates.values(), key=lambda item: (item["priority"], item["account_no"]))
    return [
        {
            "account_no": item["account_no"],
            "source": item["source"],
            "reason": " / ".join(item["reasons"]),
        }
        for item in ordered
    ]


async def insert_virtual_account(account_no: str, virtual_account_number: str, customer_code: str) -> tuple[bool, str]:
    bank = _find_bank_by_account_no(account_no)
    if not bank:
        return False, f"account_no '{account_no}' does not exist in showcase bank list"

    existing = await find_existing_virtual_account(account_no, customer_code)
    if existing:
        return False, f"mapping already exists with virtual_account '{existing}'"

    mapping = {
        "id": STATE["next_virtual_account_id"],
        "business_key": bank["business_key"],
        "subject_code": bank["subject_code"],
        "virtual_account": virtual_account_number,
        "customer_code": customer_code,
    }
    STATE["next_virtual_account_id"] += 1
    STATE["virtual_accounts"].append(mapping)
    return True, str(mapping["id"])
