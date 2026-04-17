# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from business_rules import classify_transaction, extract_fee_from_remarks, should_skip_statement
from config import SQUAD_API_KEY, USE_PRODUCTION
from db import (
    fetch_statement,
    get_all_squad_api_keys,
    get_bank_mapping_by_virtual_account,
    get_customer_info,
    get_exchange_rate,
    get_subject_name,
    insert_statement,
    reference_exists,
    resolve_squad_api_key,
    update_is_ts,
)
from logger import log
from squad import delete_webhook_log, fetch_missed_webhooks
from zerocloud import create_workflow, get_accountants, get_approvers, post_bank_fee_journal, zc_login


def _to_decimal(value: Any, default: str = "0") -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(default)


def _decimal_to_string(value: Any) -> str:
    decimal_value = _to_decimal(value)
    normalized = format(decimal_value.normalize(), "f")
    return normalized if "." in normalized else f"{normalized}.0"


def normalize_midnight(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d") + " 00:00:00"
    raw = str(value or "").strip()
    if not raw:
        return datetime.now().strftime("%Y-%m-%d") + " 00:00:00"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.strftime("%Y-%m-%d") + " 00:00:00"
    except ValueError:
        date_part = raw.split("T", 1)[0].split(" ", 1)[0]
        return f"{date_part} 00:00:00"


def _mask_key(value: str) -> str:
    if not value:
        return "<empty>"
    return value[:6] + "***" if len(value) > 6 else "***"


def build_form_data(
    stmt: dict,
    customer_identifier: str,
    subject_code: str,
    subject_name: str,
    customer_name: str,
    customer_area_code: str,
    customer_area_name: str,
    area_code: str,
    area_name: str,
    exchange_rate: float,
    approvers: list,
    accountants: list,
    real_bank_account: str,
) -> dict:
    remarks = stmt["transaction_remarks"]
    payment_type, payment_type_desc = classify_transaction(
        remarks,
        stmt.get("transaction_type", ""),
    )
    fee = _to_decimal(extract_fee_from_remarks(remarks))
    payment_amount = _to_decimal(stmt.get("deposits", "0"))
    foreign_cny_amount = payment_amount

    payment_data = {
        "create_time": datetime.now().strftime("%Y-%m-%d") + " 00:00:00",
        "payment_date": normalize_midnight(stmt["value_date"]),
        "currency_name": stmt["currency_name"],
        "currency_code": stmt["currency_name"],
        "pay_bank_account": real_bank_account or stmt["bank_account"],
        "payment_amount": _decimal_to_string(payment_amount),
        "foreign_cny_amount": _decimal_to_string(foreign_cny_amount),
        "remark": f"fee charged {fee}" if fee > 0 else "",
        "resume": payment_type_desc,
        "payment_type": payment_type,
        "type": 0,
        "account_balance": _decimal_to_string(stmt.get("account_balance", "0")),
        "pay_bank": stmt["bank"],
        "serial_number": stmt["reference"],
        "customer_code": customer_identifier,
        "customer_name": customer_name,
        "customer_area_code": customer_area_code,
        "customer_area_name": customer_area_name,
        "area_code": area_code,
        "area_name": area_name,
        "subject_code": subject_code,
        "subject_name": subject_name,
        "exchange_rate": _decimal_to_string(exchange_rate),
    }

    log(f"[FORM] showcase form data:\n{json.dumps(payment_data, indent=2, ensure_ascii=False)}")
    return {
        "zerocloud_data": {
            "sd_payment_m": [payment_data],
            "sd_payment_t1": approvers,
            "sd_payment_t2": accountants,
        }
    }


async def process_statement(statement_id: int) -> bool:
    stmt = await fetch_statement(statement_id)
    if not stmt:
        log(f"[ERROR] statement {statement_id} not found")
        return False

    should_skip, reason = should_skip_statement(stmt["transaction_remarks"])
    if should_skip:
        log(f"[SKIP] {reason}: {statement_id}")
        return True

    customer_identifier = stmt.get("customer_code") or ""
    bank_account = stmt["bank_account"]
    currency = stmt.get("currency_name", "NGN")

    async with httpx.AsyncClient(timeout=15.0) as client:
        token, ou_member_sid = await zc_login(client)
        if not token:
            log(f"[ERROR] showcase ZeroCloud login failed: statement={statement_id}")
            return False

        bank_mapping, customer_info, exchange_rate = await asyncio.gather(
            get_bank_mapping_by_virtual_account(bank_account),
            get_customer_info(customer_identifier),
            get_exchange_rate(currency),
        )

        if not bank_mapping or not bank_mapping.get("subject_code"):
            log(f"[ERROR] no bank mapping found for virtual account {bank_account}")
            return False

        subject_code = bank_mapping["subject_code"]
        subject_name = bank_mapping.get("subject_name") or await get_subject_name(subject_code)
        real_bank_account = bank_mapping.get("real_bank_account", "") or bank_account
        approvers, accountants = await asyncio.gather(
            get_approvers(client, token, real_bank_account),
            get_accountants(client, token, real_bank_account),
        )

        customer_name = ""
        customer_area_code = ""
        customer_area_name = ""
        area_code = ""
        area_name = ""
        if customer_info:
            customer_name = customer_info.get("bus_part_name", "")
            customer_area_code = customer_info.get("address_code", "") or customer_info.get("address", "")
            customer_area_name = customer_info.get("address", "")
            area_code = customer_area_code
            area_name = customer_area_name

        form_data = build_form_data(
            stmt,
            customer_identifier,
            subject_code,
            subject_name,
            customer_name,
            customer_area_code,
            customer_area_name,
            area_code,
            area_name,
            exchange_rate,
            approvers,
            accountants,
            real_bank_account,
        )

        http_ok, workflow_result = await create_workflow(client, token, ou_member_sid, form_data)
        business_success = bool(workflow_result.get("success"))
        if not http_ok or not business_success:
            log(f"[ERROR] workflow failed for statement={statement_id}: {workflow_result}")
            return False

        workflow_data = workflow_result.get("data", {})
        instance_id = str(workflow_data.get("instanceId") or "").strip()
        serial_num = str(workflow_data.get("serialNum") or "").strip()
        fee = extract_fee_from_remarks(stmt.get("transaction_remarks", ""))
        if fee > 0:
            if not instance_id or not serial_num:
                log(f"[ERROR] workflow missing instanceId/serialNum for fee journal: statement={statement_id}")
                return False
            fee_ok = await post_bank_fee_journal(
                client,
                token,
                instance_id,
                serial_num,
                stmt,
                fee,
                subject_code,
                area_code,
                customer_identifier,
            )
            if not fee_ok:
                log(f"[ERROR] fee journal failed for statement={statement_id}")
                return False

        await update_is_ts(statement_id)
        log(f"[OK] workflow chain completed: statement={statement_id}")
        return True


async def process_missed_webhooks():
    log("[MISSED] starting showcase missed webhook scan")
    api_keys = await get_all_squad_api_keys() if USE_PRODUCTION else [SQUAD_API_KEY]
    if not api_keys:
        log("[MISSED] no api keys available for showcase scan")
        return

    total = 0
    for api_key in api_keys:
        missed = await fetch_missed_webhooks(api_key)
        log(f"[MISSED] key {_mask_key(api_key)} -> {len(missed)} record(s)")
        total += len(missed)

        for item in missed:
            if isinstance(item, str):
                item = {"transaction_reference": item}
            if "payload" in item and isinstance(item["payload"], dict):
                item = item["payload"]

            ref = str(item.get("transaction_reference") or item.get("transaction_ref") or "").strip()
            if not ref:
                continue

            resolved_api_key = await resolve_squad_api_key(
                virtual_account=str(item.get("virtual_account_number") or "").strip(),
                customer_identifier=str(item.get("customer_identifier") or "").strip(),
            )
            target_api_key = resolved_api_key or api_key
            if await reference_exists(ref):
                log(f"[MISSED] reference already exists, deleting log: {ref}")
                await delete_webhook_log(ref, target_api_key)
                continue

            success, statement_id = await insert_statement(item)
            if not success:
                log(f"[MISSED] insert failed: {ref} -> {statement_id}")
                continue

            workflow_ok = await process_statement(statement_id)
            if workflow_ok:
                await delete_webhook_log(ref, target_api_key)
            else:
                log(f"[MISSED] workflow failed, log kept: {ref}")

    log(f"[MISSED] showcase scan completed, total records={total}")
