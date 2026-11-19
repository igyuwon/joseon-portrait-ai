"""인증과 요청 검증.

가이드 §8: 모바일에서 AI 서버로 직접 접근하지 않고 서비스 백엔드만 인증된 요청을
보낸다. 여기서는 API Key 헤더를 기본으로 둔다. mTLS/OAuth로 바꾸는 것은 통합 설계에
따른다(§8-2).
"""
from __future__ import annotations

import hmac

from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..config.settings import get_settings

API_KEY_HEADER = "X-API-Key"
_api_key = APIKeyHeader(name=API_KEY_HEADER, auto_error=False)


async def require_api_key(
    x_api_key: str | None = Security(_api_key),
) -> None:
    """설정에 키가 등록돼 있을 때만 검사한다.

    키를 비워 두면 인증이 꺼진다. API 명세서 v0.1은 인증 없이 연동하기로 해서 키를
    비워 두고 운영한다. 이때는 서버를 내부망에서만 열어야 한다(generation_api.py 기동 로그에서
    경고한다). 인증을 다시 쓰려면 JOSEON_API_KEYS만 설정하면 된다.
    """
    keys = get_settings().security.api_keys
    if not keys:
        return
    if x_api_key is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="API key required")
    # 타이밍 공격을 피하려고 상수 시간 비교를 쓴다.
    if not any(hmac.compare_digest(x_api_key.encode(), key.encode()) for key in keys):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid API key")


class RequestBodyLimitMiddleware:
    """JSON 파싱 전에 실제 수신 바이트를 제한한다. Chunked 요청에도 적용한다."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return

        limit = get_settings().security.max_request_bytes
        content_length = dict(scope["headers"]).get(b"content-length")
        if content_length is not None:
            try:
                size = int(content_length)
                if size < 0:
                    raise ValueError
            except ValueError:
                await JSONResponse({"detail": "Invalid Content-Length"}, 400)(
                    scope, receive, send)
                return
            if size > limit:
                await JSONResponse({"detail": f"Request body exceeds {limit} bytes"},
                                   413)(scope, receive, send)
                return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > limit:
                await JSONResponse({"detail": f"Request body exceeds {limit} bytes"},
                                   413)(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
