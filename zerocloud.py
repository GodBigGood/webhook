# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

import httpx

from db import STATE
from logger import log


def _to_decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


async def zc_login(client: httpx.AsyncClient) -> tuple[str, str]:
    return "showcase-token", "showcase-ou-member"


async def get_approvers(client: httpx.AsyncClient, token: str, bank_account: str) -> list:
    return list(STATE["approvers_by_account"].get(bank_account, []))


async def get_accountants(client: httpx.AsyncClient, token: str, bank_account: str) -> list:
    return list(STATE["accountants_by_account"].get(bank_account, []))


async def post_bank_fee_journal(
    client: httpx.AsyncClient,
    token: str,
    instance_id: str,
    serial_num: str,
    stmt: dict,
    fee: float,
    subject_code: str,
    area_code: str,
    customer_identifier: str,
) -> bool:
    if fee <= 0:
        log("[FEE] no bank fee, skipped")
        return True
    if not instance_id or not serial_num:
        log("[FEE] failed: missing instanceId or serialNum")
        return False
    if not subject_code:
        log("[FEE] failed: missing subject_code")
        return False

    payload = {
        "InstanceId": instance_id,
        "AliWorkCode": f"{serial_num}-F",
        "Memo": f"Bank Charge - {stmt.get('reference', '')}",
        "Lines": [
            {
                "AcctCode": "630001",
                "Debit": str(fee),
                "Credit": "0",
                "ProfitCode": area_code,
                "U_CardCode": customer_identifier or None,
            },
            {
                "AcctCode": subject_code,
                "Debit": "0",
                "Credit": str(fee),
                "ProfitCode": area_code,
                "U_CardCode": customer_identifier or None,
            },
        ],
    }
    log(f"[FEE] showcase journal payload:\n{json.dumps(payload, indent=2, ensure_ascii=False)}")
    return True


async def create_workflow(
    client: httpx.AsyncClient,
    token: str,
    ou_member_sid: str,
    form_data: dict,
) -> tuple[bool, dict]:
    rows = form_data.get("zerocloud_data", {}).get("sd_payment_m", [])
    payment = rows[0] if rows else {}
    amount = _to_decimal(payment.get("payment_amount", "0"))
    subject_code = str(payment.get("subject_code") or "").strip()
    customer_code = str(payment.get("customer_code") or "").strip()

    if amount <= 0:
        result = {"success": False, "message": "payment_amount must be greater than zero", "data": {}}
        log(f"[WORKFLOW] showcase response:\n{json.dumps(result, indent=2, ensure_ascii=False)}")
        return True, result

    if not subject_code:
        result = {"success": False, "message": "subject_code is required", "data": {}}
        log(f"[WORKFLOW] showcase response:\n{json.dumps(result, indent=2, ensure_ascii=False)}")
        return True, result

    serial = f"WF-SHOW-{STATE['next_workflow_serial']:04d}"
    STATE["next_workflow_serial"] += 1
    result = {
        "success": True,
        "message": "Workflow created in showcase mode",
        "data": {
            "instanceId": str(uuid4()),
            "serialNum": serial,
            "customerCode": customer_code,
        },
    }
    STATE["workflow_runs"].append(
        {
            "serial": serial,
            "customer_code": customer_code,
            "subject_code": subject_code,
            "amount": str(amount),
        }
    )
    log(f"[WORKFLOW] showcase payload:\n{json.dumps(form_data, indent=2, ensure_ascii=False)}")
    log(f"[WORKFLOW] showcase response:\n{json.dumps(result, indent=2, ensure_ascii=False)}")
    return True, result
