"""테스트 공용 설정.

GPU 없이 전부 돌아가야 한다. StubGenerator를 강제하고, 임계값은 테스트가 의도한
경로만 타도록 느슨하게 둔다.
"""
from __future__ import annotations

import base64
import io
import os
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JOSEON_STUB_GENERATOR", "1")
    monkeypatch.setenv("JOSEON_API_KEYS", "")          # 테스트에서는 인증 끔
    monkeypatch.setenv("JOSEON_MIN_OUTPUT_SIDE", "256")
    monkeypatch.setenv("JOSEON_MIN_IDENTITY", "0.0")   # 대리 지표라 통과만 확인
    monkeypatch.setenv("JOSEON_OUTPUT_REQUIRE_FACE", "0")
    # 프리셋 레지스트리는 lru_cache를 쓰므로 환경이 바뀌면 비워 준다.
    from app.services import preset_registry
    preset_registry._registry.cache_clear()
    yield
    preset_registry._registry.cache_clear()


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.fixture
def selfie_bytes() -> bytes:
    """실제 셀피. 없으면 해당 테스트는 건너뛴다."""
    path = FIXTURES / "selfie.jpg"
    if not path.exists():
        pytest.skip("tests/fixtures/selfie.jpg 가 없습니다")
    return path.read_bytes()


@pytest.fixture
def glasses_photo_bytes() -> bytes:
    """안경을 쓴 실제 사진. 없으면 해당 테스트는 건너뛴다."""
    path = ROOT / "assets" / "john.jpeg"
    if not path.exists():
        pytest.skip("assets/john.jpeg 가 없습니다")
    return path.read_bytes()


@pytest.fixture
def blank_image_bytes() -> bytes:
    """얼굴이 없는 이미지."""
    return png_bytes(Image.new("RGB", (800, 1000), (200, 200, 200)))


@pytest.fixture
def tiny_image_bytes() -> bytes:
    """최소 해상도 미달."""
    return png_bytes(Image.new("RGB", (64, 64), (128, 128, 128)))


@pytest.fixture
def noise_image_bytes() -> bytes:
    """얼굴은 없지만 해상도는 충분한 이미지."""
    image = Image.new("RGB", (800, 1000), (90, 90, 90))
    draw = ImageDraw.Draw(image)
    for i in range(0, 800, 40):
        draw.line([(i, 0), (i, 1000)], fill=(140, 140, 140), width=3)
    return png_bytes(image)


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from app.main import create_app

    with TestClient(create_app()) as test_client:
        yield test_client


def make_request(face_png: bytes, preset_id: str = "JOSEON_MALE_001",
                 mime: str = "image/png", style_id: str | None = None) -> dict:
    body = {
        "preset_id": preset_id,
        "face_image": {"mime_type": mime, "data_base64": b64(face_png)},
    }
    if style_id is not None:   # 생략하면 서버 기본 화풍(PHOTOREAL_V1)
        body["style_id"] = style_id
    return body
