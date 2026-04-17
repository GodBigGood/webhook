# -*- coding: utf-8 -*-
import hmac
import hashlib
from logger import log


def verify_signature(
    payload_body: bytes,
    signature_header: str | None,
    payload: dict,
    webhook_secret: str,
) -> bool:
    if not signature_header or not webhook_secret:
        return False
    if payload.get("version") == "v3":
        sig_str = (
            f"{payload.get('transaction_reference', '')}|"
            f"{payload.get('virtual_account_number', '')}|"
            f"{payload.get('currency', '')}|"
            f"{payload.get('principal_amount', '')}|"
            f"{payload.get('settled_amount', '')}|"
            f"{payload.get('customer_identifier', '')}"
        )
        computed = hmac.new(webhook_secret.encode(), sig_str.encode(), hashlib.sha512).hexdigest()
        log("[SIGNATURE] V3 mode")
    else:
        computed = hmac.new(webhook_secret.encode(), payload_body, hashlib.sha512).hexdigest()
        log("[SIGNATURE] V2 mode")
    valid = hmac.compare_digest(computed, signature_header)
    log(f"[SIGNATURE] Valid: {valid}")
    return valid
