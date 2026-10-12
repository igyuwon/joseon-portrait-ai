"""입력 품질 검사 (가이드 §7 테스트표의 입력 항목)."""
from __future__ import annotations

from app.config import InputQualityConfig
from app.schemas import ReasonCode
from app.services import input_quality

ALLOWED = ("image/jpeg", "image/png")


def test_decode_failure_returns_invalid_image():
    decoded, report = input_quality.validate(
        b"not an image", "image/png", InputQualityConfig(), ALLOWED)
    assert decoded is None
    assert report.reason_code is ReasonCode.INVALID_IMAGE


def test_unsupported_mime_rejected(blank_image_bytes):
    decoded, report = input_quality.validate(
        blank_image_bytes, "image/gif", InputQualityConfig(), ALLOWED)
    assert decoded is None
    assert report.reason_code is ReasonCode.UNSUPPORTED_MIME


def test_small_image_rejected(tiny_image_bytes):
    decoded, report = input_quality.validate(
        tiny_image_bytes, "image/png", InputQualityConfig(), ALLOWED)
    assert decoded is None
    assert report.reason_code is ReasonCode.IMAGE_TOO_SMALL


def test_no_face_rejected(noise_image_bytes):
    decoded, report = input_quality.validate(
        noise_image_bytes, "image/png", InputQualityConfig(), ALLOWED)
    assert decoded is None
    assert report.reason_code is ReasonCode.FACE_NOT_DETECTED
    assert report.metrics["face_count"] == 0.0


def test_real_selfie_passes(selfie_bytes):
    decoded, report = input_quality.validate(
        selfie_bytes, "image/jpeg", InputQualityConfig(), ALLOWED)
    assert report.passed, f"셀피가 불합격: {report.reason_code} {report.metrics}"
    assert decoded is not None
    x, y, w, h = decoded.face_box
    assert w > 0 and h > 0
    # 측정치는 수치만 담기고 이미지 내용은 들어가지 않는다(§8-3).
    assert set(report.metrics) <= {"face_count", "face_ratio", "blur_variance",
                                   "roll_deg", "yaw_deg"}


def test_face_too_small_threshold(selfie_bytes):
    """임계값을 비현실적으로 올리면 FACE_TOO_SMALL로 떨어져야 한다."""
    import dataclasses

    config = dataclasses.replace(InputQualityConfig(), min_face_ratio=0.99)
    decoded, report = input_quality.validate(
        selfie_bytes, "image/jpeg", config, ALLOWED)
    assert decoded is None
    assert report.reason_code is ReasonCode.FACE_TOO_SMALL


def test_blur_threshold(selfie_bytes):
    import dataclasses

    config = dataclasses.replace(InputQualityConfig(),
                                 min_blur_variance=10_000_000.0)
    decoded, report = input_quality.validate(
        selfie_bytes, "image/jpeg", config, ALLOWED)
    assert decoded is None
    assert report.reason_code is ReasonCode.IMAGE_BLURRY
