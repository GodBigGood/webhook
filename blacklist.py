# -*- coding: utf-8 -*-
"""
IP 黑名单中间件：访问非法路径的 IP 封锁 24 小时。
"""
from datetime import datetime, timedelta
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from logger import log

# 合法路径集合（精确匹配前缀即可）
_ALLOWED_PREFIXES = (
    "/api/squad/webhook",
    "/api/squad/redirect",
    "/log",
    "/missed-webhook/check",
    "/accounts",
    "/new_account",
    "/docs",
    "/openapi.json",
    "/redoc",
    "/favicon.ico",
)

# { ip: unblock_datetime }
_blacklist: dict[str, datetime] = {}

_BLOCK_DURATION = timedelta(hours=24)


def _is_allowed_path(path: str) -> bool:
    for prefix in _ALLOWED_PREFIXES:
        if path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
            return True
    return False


class BlacklistMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # 获取真实 IP（兼容反向代理）
        forwarded_for = request.headers.get("X-Forwarded-For")
        ip = forwarded_for.split(",")[0].strip() if forwarded_for else request.client.host

        now = datetime.utcnow()

        # 检查黑名单
        if ip in _blacklist:
            if now < _blacklist[ip]:
                remaining = int((_blacklist[ip] - now).total_seconds() / 3600)
                return Response(
                    content=f"Forbidden: your IP is blocked for {remaining} more hour(s).",
                    status_code=403,
                )
            else:
                del _blacklist[ip]

        # 检查路径合法性
        path = request.url.path
        if not _is_allowed_path(path):
            _blacklist[ip] = now + _BLOCK_DURATION
            log(f"[BLACKLIST] IP {ip} 访问非法路径 {path}，已封锁 24 小时")
            return Response(
                content="Not Found",
                status_code=404,
            )

        return await call_next(request)
