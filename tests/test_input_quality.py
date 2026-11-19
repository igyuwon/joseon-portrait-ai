"""입력 품질 검사 (가이드 §7 테스트표의 입력 항목)."""
from __future__ import annotations

import pytest

from src.config.settings import InputQualityConfig
from src.inference.schemas import ReasonCode
from src.inference import input_quality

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
                                   "eye_count", "roll_deg", "yaw_deg"}
    assert report.metrics["eye_count"] == 2.0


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


# ----------------------------------------------------------------- 눈 검출 거부

def _cover_eyes(image_bytes: bytes) -> bytes:
    """셀피의 두 눈을 검은 타원으로 덮는다(선글라스 조건과 같은 효과)."""
    import io

    import cv2
    import numpy as np
    from PIL import Image, ImageDraw

    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    decoded, report = input_quality.check_face_image(image, InputQualityConfig())
    assert decoded is not None, report
    x, y, w, h = decoded.face_box
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    eyes = input_quality._find_eyes(gray[y:y + h, x:x + w])
    assert eyes is not None
    draw = ImageDraw.Draw(image)
    r = 0.42 * (eyes[1][0] - eyes[0][0])
    for ex, ey in eyes:
        draw.ellipse((x + ex - r, y + ey - r, x + ex + r, y + ey + r),
                     fill=(14, 14, 16))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_covered_eyes_rejected(selfie_bytes):
    """눈이 가려지면 EYES_NOT_DETECTED. 모델이 눈을 지어내는 입력을 생성 전에 거른다."""
    decoded, report = input_quality.validate(
        _cover_eyes(selfie_bytes), "image/png", InputQualityConfig(), ALLOWED)
    assert decoded is None
    assert report.reason_code is ReasonCode.EYES_NOT_DETECTED
    assert report.metrics["eye_count"] == 0.0
    assert "roll_deg" not in report.metrics


def test_covered_eyes_pass_when_not_required(selfie_bytes):
    """JOSEON_REQUIRE_EYES=0이면 포즈 판정만 건너뛰고 통과한다."""
    import dataclasses

    config = dataclasses.replace(InputQualityConfig(), require_eyes=False)
    decoded, report = input_quality.validate(
        _cover_eyes(selfie_bytes), "image/png", config, ALLOWED)
    assert report.passed, report
    assert decoded is not None
    assert report.metrics["eye_count"] == 0.0


def test_glasses_photo_not_rejected(glasses_photo_bytes):
    """안경을 쓴 정상 사진은 눈 검출에 성공해야 한다(오거부 방지)."""
    decoded, report = input_quality.validate(
        glasses_photo_bytes, "image/jpeg", InputQualityConfig(), ALLOWED)
    assert report.passed, f"안경 사진이 불합격: {report.reason_code} {report.metrics}"
    assert decoded is not None
    assert report.metrics["eye_count"] == 2.0


def test_secondary_face_boxes_are_ignored(selfie_bytes, monkeypatch):
    """가장 큰 얼굴보다 훨씬 작은 검출 박스는 얼굴 수에 세지 않는다.

    휴대폰 원본(2500px대)에서 Haar 분류기가 머리카락·옷 주름에서 96~356px짜리 가짜
    얼굴을 함께 찾아 MULTIPLE_FACES로 오거절했다(2026-11-05, 실제 사진 4장 중 3장).
    """
    real = input_quality._detect_faces

    def with_noise(image, detector=None):
        boxes = real(image, detector)
        x, y, w, h = boxes[0]
        return boxes + [(x + w, y + h, w // 10, h // 10)]   # 주인공 폭의 10%

    monkeypatch.setattr(input_quality, "_detect_faces", with_noise)
    decoded, report = input_quality.validate(
        selfie_bytes, "image/jpeg", InputQualityConfig(), ALLOWED)
    assert report.passed, report
    assert report.metrics["face_count"] == 1.0


def test_detection_boxes_are_in_original_coordinates(selfie_bytes):
    """검출은 축소본에서 하지만 박스는 원본 좌표로 돌려준다."""
    import io

    import numpy as np
    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(Image.open(io.BytesIO(selfie_bytes))).convert("RGB")
    assert max(image.size) > input_quality._DETECT_MAX_SIDE   # 축소 경로를 타는 크기
    decoded, report = input_quality.check_face_image(image, InputQualityConfig())
    assert report.passed, report
    x, y, w, h = decoded.face_box
    assert w > 0.3 * min(image.size)          # 셀피의 얼굴은 짧은 변의 30% 이상
    assert x + w <= image.width and y + h <= image.height
    assert np.asarray(image)[y:y + h, x:x + w].size > 0


def test_blur_score_is_resolution_independent(selfie_bytes):
    """같은 사진은 원본이든 절반 크기든 비슷한 선명도 점수로 통과하고, 흐리면 떨어진다.

    이전에는 원본 해상도 그대로 라플라시안 분산을 재서 같은 사진이 원본(244)에서는
    기준 근처, 1/4 축소(692)에서는 여유 있게 통과하는 식으로 해상도에 끌려갔다.
    """
    import io

    from PIL import Image, ImageFilter, ImageOps

    config = InputQualityConfig()
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(selfie_bytes))).convert("RGB")
    half = image.resize((image.width // 2, image.height // 2), Image.LANCZOS)
    _, full_report = input_quality.check_face_image(image, config)
    _, half_report = input_quality.check_face_image(half, config)
    assert full_report.passed and half_report.passed
    a, b = full_report.metrics["blur_variance"], half_report.metrics["blur_variance"]
    assert 0.6 < b / a < 1.4, (a, b)

    face_w = full_report.metrics["face_ratio"] * min(image.size)
    blurred = image.filter(ImageFilter.GaussianBlur(face_w * 0.01))   # 얼굴 폭의 1%
    decoded, report = input_quality.check_face_image(blurred, config)
    assert decoded is None
    assert report.reason_code is ReasonCode.IMAGE_BLURRY


# ------------------------------------------------------------------ 검출기(YuNet / Haar)

def _decode(selfie_bytes):
    import io

    from PIL import Image, ImageOps

    return ImageOps.exif_transpose(Image.open(io.BytesIO(selfie_bytes))).convert("RGB")


def test_default_detector_is_yunet_and_haar_is_selectable(selfie_bytes, monkeypatch):
    """기본 검출기는 YuNet이고, JOSEON_FACE_DETECTOR=haar로 예전 검출기를 고를 수 있다.
    두 검출기는 같은 관례의 박스를 돌려준다(뒤 단계 기준을 공유하기 위해)."""
    import numpy as np

    assert InputQualityConfig().face_detector == "yunet"
    rgb = np.asarray(_decode(selfie_bytes))
    (yx, yy, yw, yh), = input_quality._detect_faces(rgb, "yunet")
    (hx, hy, hw, hh), = input_quality._detect_faces(rgb, "haar")
    assert abs(yw - yh) <= 2                                   # 정사각형 관례
    assert 0.8 < yw / hw < 1.25                                # 크기가 비슷하다
    assert abs((yx + yw / 2) - (hx + hw / 2)) < 0.15 * hw      # 중심이 비슷하다
    assert abs((yy + yh / 2) - (hy + hh / 2)) < 0.15 * hh

    monkeypatch.setenv("JOSEON_FACE_DETECTOR", "haar")
    assert InputQualityConfig().face_detector == "haar"
    assert input_quality._detect_faces(rgb) == [(hx, hy, hw, hh)]


def test_yunet_finds_faces_haar_misses(selfie_bytes):
    """어두운 사진과 기울어진 얼굴: Haar는 놓치고 YuNet은 찾는다(face_detect_probe 실험)."""
    import numpy as np

    image = _decode(selfie_bytes)
    dark = (np.asarray(image) * 0.15).astype(np.uint8)
    tilted = np.asarray(image.rotate(45, fillcolor=(128, 128, 128)))
    for variant in (dark, tilted):
        assert input_quality._detect_faces(variant, "haar") == []
        assert len(input_quality._detect_faces(variant, "yunet")) == 1


def test_missing_detector_model_is_reported(selfie_bytes, monkeypatch, tmp_path):
    import numpy as np

    monkeypatch.setenv("JOSEON_ASSETS_DIR", str(tmp_path))
    monkeypatch.setattr(input_quality, "_local", type(input_quality._local)())
    with pytest.raises(FileNotFoundError):
        input_quality._detect_faces(np.asarray(_decode(selfie_bytes)), "yunet")
