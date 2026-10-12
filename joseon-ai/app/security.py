"""인증과 요청 검증.

가이드 §8: 모바일에서 AI 서버로 직접 접근하지 않고 서비스 백엔드만 인증된 요청을
보낸다. 여기서는 API Key 헤더를 기본으로 둔다. mTLS/OAuth로 바꾸는 것은 통합 설계에
따른다(§8-2).
"""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, Request, status

from .config import get_settings

API_KEY_HEADER = "X-API-Key"


async def require_api_key(
    x_api_key: str | None = Header(default=None, alias=API_KEY_HEADER),
) -> None:
    """설정에 키가 등록돼 있을 때만 검사한다.

    키를 비워 두면 인증이 꺼진다. 개발 환경 전용이며, 운영 배포 시 JOSEON_API_KEYS를
    반드시 설정해야 한다(main.py 기동 로그에서 경고한다).
    """
    keys = get_settings().security.api_keys
    if not keys:
        return
    if x_api_key is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="API key required")
    # 타이밍 공격을 피하려고 상수 시간 비교를 쓴다.
    if not any(hmac.compare_digest(x_api_key, key) for key in keys):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid API key")


async def enforce_body_limit(request: Request) -> None:
    """본문 크기 상한. Base64는 원본보다 약 1.37배 커진다(§8-4)."""
    limit = get_settings().security.max_request_bytes
    content_length = request.headers.get("content-length")
    if content_length is None:
        return
    try:
        size = int(content_length)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Content-Length") from None
    if size > limit:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Request body exceeds {limit} bytes")
