# -*- coding: utf-8 -*-
"""Squad Webhook Showcase service."""
import json
from bootstrap import verify_runtime_dependencies

verify_runtime_dependencies("core")

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from config import (
    APP_HOST,
    APP_PORT,
    ENV_DETECTION_REASON,
    MISSED_WEBHOOK_INTERVAL,
    RUNTIME_LABEL,
    SQUAD_API_KEY,
    SQUAD_BASE_URL,
    USE_PRODUCTION,
)
from logger import get_log_file_path, log, log_json, read_recent_logs
from db import (
    init_db_pool, close_db_pool, reference_exists, insert_statement,
    get_squad_api_key_by_virtual_account,
)
from signature import verify_signature
from processor import process_statement, process_missed_webhooks
from new_account import router as new_account_router
from blacklist import BlacklistMiddleware


async def missed_webhook_scheduler():
    while True:
        try:
            await process_missed_webhooks()
        except Exception as e:
            log(f"[ERROR] missed webhook 定时任务异常: {e}")
        await asyncio.sleep(MISSED_WEBHOOK_INTERVAL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db_pool()
    log(f"[INFO] 服务启动 ({RUNTIME_LABEL})")
    log(f"[INFO] API URL: {SQUAD_BASE_URL}")
    log(f"[INFO] Environment detection: {ENV_DETECTION_REASON}")
    log(f"[INFO] Log file: {get_log_file_path()}")
    task = asyncio.create_task(missed_webhook_scheduler())
    yield
    task.cancel()
    await close_db_pool()


app = FastAPI(lifespan=lifespan)
app.add_middleware(BlacklistMiddleware)
app.include_router(new_account_router)

# 合法路径白名单（中间件放行这些路径）
ALLOWED_PATHS = {
    "/api/squad/webhook",
    "/api/squad/redirect",
    "/log",
    "/missed-webhook/check",
    "/accounts",
    "/new_account",
    "/new_account/upload",
    "/new_account/progress",
    "/docs",
    "/openapi.json",
    "/redoc",
}


@app.post("/api/squad/webhook")
async def webhook(request: Request):
    body = await request.body()
    headers = dict(request.headers)
    body_text = body.decode("utf-8", errors="replace")

    log_json("[WEBHOOK] Headers:", headers)

    try:
        payload = json.loads(body_text)
        log_json("[WEBHOOK] Raw Body:", payload)
    except json.JSONDecodeError:
        log(f"[WEBHOOK] Raw Body:\n{body_text or '<empty>'}")
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    virtual_account = payload.get("virtual_account_number", "").strip()
    if not virtual_account:
        log("[ERROR] webhook 缺少 virtual_account_number")
        return JSONResponse({"error": "Missing virtual_account_number"}, status_code=400)

    if USE_PRODUCTION:
        webhook_secret = await get_squad_api_key_by_virtual_account(virtual_account)
        if not webhook_secret:
            log(f"[ERROR] 未找到虚拟账号 {virtual_account} 对应的 API Key")
            return JSONResponse({"error": "Unknown virtual account"}, status_code=400)
    else:
        webhook_secret = SQUAD_API_KEY

    signature = request.headers.get("X-Squad-Signature")
    if not verify_signature(body, signature, payload, webhook_secret):
        log(f"[ERROR] 签名验证失败: virtual_account={virtual_account}")
        return JSONResponse({"error": "Invalid signature"}, status_code=401)

    ref = payload.get("transaction_reference", "")
    if ref and await reference_exists(ref):
        log(f"[SKIP] 重复 webhook: {ref}")
        return JSONResponse({"status": "duplicate", "reference": ref}, status_code=200)

    success, result = await insert_statement(payload)
    if not success:
        log(f"[ERROR] 数据库插入失败: {result}")
        return JSONResponse({"status": "error", "message": result}, status_code=500)

    log(f"[INFO] 数据库插入成功，ID: {result}")
    asyncio.create_task(process_statement(result))
    return JSONResponse({"status": "success", "id": result}, status_code=200)


@app.api_route("/api/squad/redirect", methods=["GET", "POST"])
async def redirect_callback(request: Request):
    log(f"[REDIRECT] {request.method}")
    body = await request.body()
    body_text = body.decode("utf-8", errors="replace") if body else ""
    try:
        payload = json.loads(body_text)
        log_json("[REDIRECT] Data:", payload)
    except json.JSONDecodeError:
        log(f"[REDIRECT] Data:\n{body_text or 'None'}")
    return JSONResponse({"status": "ok"})


@app.get("/log")
async def view_logs():
    content = read_recent_logs()
    return PlainTextResponse(content, media_type="text/plain; charset=utf-8")


@app.post("/missed-webhook/check")
async def manual_missed_check():
    """手动触发 missed webhook 校验"""
    asyncio.create_task(process_missed_webhooks())
    return JSONResponse({"status": "triggered"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("webhook_squad:app", host=APP_HOST, port=APP_PORT, reload=False)
