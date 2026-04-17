# -*- coding: utf-8 -*-
from __future__ import annotations

from copy import deepcopy
from typing import Any


DEMO_BANKS: list[dict[str, Any]] = [
    {
        "id": 1,
        "business_key": "BK100",
        "account_no": "3001253221",
        "subject_code": "110138",
        "remark": "GT BANK SHOWCASE COLLECTION - 3001253221",
        "open_bank": "GT Bank",
        "api_sk": "demo_prod_alpha_collection_key",
        "enabled": 1,
    },
    {
        "id": 2,
        "business_key": "BK200",
        "account_no": "3003831957",
        "subject_code": "110245",
        "remark": "ZENITH SHOWCASE COLLECTION - 3003831957",
        "open_bank": "Zenith Bank",
        "api_sk": "demo_prod_beta_collection_key",
        "enabled": 1,
    },
    {
        "id": 3,
        "business_key": "BK300",
        "account_no": "3010028840",
        "subject_code": "110310",
        "remark": "UBA SHOWCASE COLLECTION - 3010028840",
        "open_bank": "UBA",
        "api_sk": "demo_prod_gamma_collection_key",
        "enabled": 1,
    },
]

DEMO_CUSTOMERS: list[dict[str, Any]] = [
    {
        "business_key": "CUS100",
        "bus_part_code": "SOK0014",
        "bus_part_name": "SOK-UZO TRADING",
        "address_code": "SOK",
        "address": "Lagos Mainland",
        "mobile_num": "08031234567",
        "email": "collections@sok-showcase.example",
    },
    {
        "business_key": "CUS200",
        "bus_part_code": "KAN0003",
        "bus_part_name": "KAN-MADUKA AKU GLOBAL VENTURES",
        "address_code": "KAN",
        "address": "Kano Central",
        "mobile_num": "08039876543",
        "email": "finance@kan-showcase.example",
    },
    {
        "business_key": "CUS300",
        "bus_part_code": "KAN0001",
        "bus_part_name": "KAN-ALPHA FARM PRODUCE",
        "address_code": "KAN",
        "address": "Kano Industrial Layout",
        "mobile_num": "08030001111",
        "email": "ops@kan-alpha.example",
    },
    {
        "business_key": "CUS400",
        "bus_part_code": "PHC0012",
        "bus_part_name": "PHC RIVER SUPPLIES",
        "address_code": "PHC",
        "address": "Port Harcourt Wharf",
        "mobile_num": "08035557777",
        "email": "cashier@phc-showcase.example",
    },
]

DEMO_VIRTUAL_ACCOUNTS: list[dict[str, Any]] = [
    {
        "id": 1,
        "business_key": "BK100",
        "subject_code": "110138",
        "virtual_account": "4169697278",
        "customer_code": "SOK0014",
    },
    {
        "id": 2,
        "business_key": "BK200",
        "subject_code": "110245",
        "virtual_account": "4170021134",
        "customer_code": "KAN0001",
    },
    {
        "id": 3,
        "business_key": "BK300",
        "subject_code": "110310",
        "virtual_account": "4175589912",
        "customer_code": "PHC0012",
    },
]

DEMO_EXCHANGE_RATES: dict[str, float] = {
    "NGN": 1.0,
    "USD": 1532.45,
    "EUR": 1668.10,
}

DEMO_APPROVERS_BY_ACCOUNT: dict[str, list[dict[str, str]]] = {
    "3001253221": [
        {"user_name": "Showcase Treasury Lead", "ou_role_code": "TREASURY_LEAD"},
        {"user_name": "Showcase Finance Manager", "ou_role_code": "FINANCE_MANAGER"},
    ],
    "3003831957": [
        {"user_name": "Regional Controller", "ou_role_code": "REGIONAL_CONTROLLER"},
    ],
}

DEMO_ACCOUNTANTS_BY_ACCOUNT: dict[str, list[dict[str, str]]] = {
    "3001253221": [
        {"p_name": "General Accountant", "p_account": "ACC-1001"},
    ],
    "3003831957": [
        {"p_name": "Receivables Accountant", "p_account": "ACC-2042"},
    ],
}

DEMO_MISSED_WEBHOOKS_BY_KEY: dict[str, list[dict[str, Any]]] = {
    "demo_prod_alpha_collection_key": [
        {
            "transaction_reference": "REF-DEMO-MISSED-1001",
            "virtual_account_number": "4169697278",
            "principal_amount": "25000.00",
            "settled_amount": "24980.00",
            "fee_charged": "20.00",
            "transaction_date": "2026-04-16T09:20:11+01:00",
            "merchant_settlement_date": "2026-04-16T09:20:11+01:00",
            "customer_identifier": "SOK0014",
            "transaction_indicator": "C",
            "remarks": "Transfer from SOK-UZO TRADING",
            "currency": "NGN",
            "channel": "virtual-account",
            "sender_name": "SOK-UZO TRADING",
        }
    ],
    "demo_prod_beta_collection_key": [
        {
            "payload": {
                "transaction_reference": "REF-DEMO-MISSED-2001",
                "virtual_account_number": "4170021134",
                "principal_amount": "8100.00",
                "settled_amount": "8100.00",
                "fee_charged": "0.00",
                "transaction_date": "2026-04-16T14:08:51+01:00",
                "merchant_settlement_date": "2026-04-16T14:08:51+01:00",
                "customer_identifier": "KAN0001",
                "transaction_indicator": "C",
                "remarks": "Transfer from farm produce settlement",
                "currency": "NGN",
                "channel": "bank-transfer",
                "sender_name": "KAN-ALPHA FARM PRODUCE",
            }
        }
    ],
}


def build_demo_state() -> dict[str, Any]:
    return {
        "banks": deepcopy(DEMO_BANKS),
        "customers": deepcopy(DEMO_CUSTOMERS),
        "virtual_accounts": deepcopy(DEMO_VIRTUAL_ACCOUNTS),
        "exchange_rates": deepcopy(DEMO_EXCHANGE_RATES),
        "approvers_by_account": deepcopy(DEMO_APPROVERS_BY_ACCOUNT),
        "accountants_by_account": deepcopy(DEMO_ACCOUNTANTS_BY_ACCOUNT),
        "missed_webhooks_by_key": deepcopy(DEMO_MISSED_WEBHOOKS_BY_KEY),
        "statements": [],
        "workflow_runs": [],
        "next_statement_id": 1001,
        "next_virtual_account_id": 101,
        "next_virtual_account_number": 4186000000,
        "next_workflow_serial": 501,
    }
