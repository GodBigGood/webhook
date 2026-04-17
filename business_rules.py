# -*- coding: utf-8 -*-
"""Shared business rules derived from production webhook data."""

import re


def classify_transaction(remarks: str, transaction_type: str = "") -> tuple[str, str]:
    text = (remarks or "").strip()
    text_upper = text.upper()
    type_text = (transaction_type or "").strip()
    type_upper = type_text.upper()

    if type_text:
        if "INSIDE" in type_upper or "INTERNAL" in type_upper or "内部" in type_text:
            return "2", type_text
        if "INTEREST" in type_upper or "利息" in type_text:
            return "3", type_text
        return "1", type_text

    if "INSIDE" in text_upper:
        return "2", "Internal Transfer"
    if "INTEREST" in text_upper:
        return "3", "Interest"
    return "1", "Normal Receipt"


def should_skip_statement(remarks: str) -> tuple[bool, str]:
    text = (remarks or "").strip()
    text_upper = text.upper()
    text_compact = text_upper.replace(" ", "")

    if "INSIDE" in text_upper:
        return True, "internal transfer"
    if "OPENINGBALANCE" in text_compact:
        return True, "opening balance"
    if "INTEREST" in text_upper:
        return True, "interest"
    return False, ""


def extract_channel_from_remarks(remarks: str) -> str:
    marker = " | 付款方式: "
    if marker not in (remarks or ""):
        return ""
    return remarks.split(marker, 1)[1].strip()


def extract_fee_from_remarks(remarks: str) -> float:
    text = (remarks or "").strip()
    match = re.search(r"(?:手续费|fee\s*charged)\s*:?\s*([0-9]+(?:\.[0-9]+)?)", text, flags=re.IGNORECASE)
    if not match:
        return 0.0
    return float(match.group(1))
