# -*- coding: utf-8 -*-
from __future__ import annotations

from copy import deepcopy
from typing import Any

from db import STATE, get_squad_api_key_by_account_no
from logger import log


def _next_virtual_account_number() -> str:
    number = str(STATE["next_virtual_account_number"])
    STATE["next_virtual_account_number"] += 1
    return number


async def fetch_missed_webhooks(api_key: str) -> list:
    data = deepcopy(STATE["missed_webhooks_by_key"].get(api_key, []))
    log(f"[MISSED] showcase webhook/logs for key {api_key[:6]}*** -> {len(data)} record(s)")
    return data


async def delete_webhook_log(transaction_ref: str, api_key: str):
    rows = STATE["missed_webhooks_by_key"].get(api_key, [])
    before = len(rows)
    STATE["missed_webhooks_by_key"][api_key] = [
        item
        for item in rows
        if (item.get("transaction_reference") or item.get("payload", {}).get("transaction_reference")) != transaction_ref
    ]
    after = len(STATE["missed_webhooks_by_key"][api_key])
    log(f"[MISSED] showcase delete {transaction_ref}: removed={before - after}")


async def create_virtual_account(record: dict[str, Any], api_key: str) -> tuple[int, dict[str, Any]]:
    beneficiary_account = str(record.get("beneficiary_account") or "").strip()
    expected_key = await get_squad_api_key_by_account_no(beneficiary_account)
    if not beneficiary_account:
        return 400, {"success": False, "message": "beneficiary_account is required", "data": {}}
    if not api_key or api_key != expected_key:
        return 403, {"success": False, "message": "api key does not match beneficiary_account", "data": {}}

    virtual_account_number = _next_virtual_account_number()
    payload = {
        "success": True,
        "message": "Showcase virtual account created",
        "data": {
            "virtual_account_number": virtual_account_number,
            "customer_identifier": str(record.get("customer_identifier") or "").strip(),
            "beneficiary_account": beneficiary_account,
            "business_name": str(record.get("business_name") or "").strip(),
        },
    }
    log(
        "[NEW_ACCOUNT] showcase virtual account created",
        f"customer={record.get('customer_identifier', '')} va={virtual_account_number}",
    )
    return 201, payload
