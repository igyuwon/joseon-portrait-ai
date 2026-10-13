"""입력 얼굴 사진 품질 검사.

가이드 §3.1: 입력 불합격은 생성 GPU 작업을 시작하지 않고 즉시 거부한다. 그래서 이
모듈은 CPU만 쓰고 모델 로딩 없이 빠르게 끝나야 한다.

검출기는 OpenCV Haar cascade를 쓴다. 가볍고 추가 의존성이 없으며 정면 얼굴에
충분하다. 포즈(yaw/roll) 판정은 눈 검출 결과로 근사한다. 정밀한 랜드마크가
필요해지면 mediapipe로 교체할 수 있도록 _detect_faces/_estimate_pose만 바꾸면
되게 분리해 두었다.

측정치(metrics)는 전부 수치이고 이미지 내용이 아니다. 로그에 남겨도 §8-3에
위배되지 않으며, 임계값을 데이터로 확정할 때 근거가 된다(§9).
"""
from __future__ import annotations

import io
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from ..config import InputQualityConfig
from ..schemas import QualityReport, ReasonCode

_face_cascade: cv2.CascadeClassifier | None = None
_eye_cascade: cv2.CascadeClassifier | None = None


def _cascades() -> tuple[cv2.CascadeClassifier, cv2.CascadeClassifier]:
    global _face_cascade, _eye_cascade
    if _face_cascade is None:
        base = cv2.data.haarcascades
        _face_cascade = cv2.CascadeClassifier(
            base + "haarcascade_frontalface_default.xml")
        _eye_cascade = cv2.CascadeClassifier(base + "haarcascade_eye.xml")
    return _face_cascade, _eye_cascade


@dataclass
class DecodedFace:
    """검사를 통과한 입력. 생성 단계로 넘긴다."""

    image: Image.Image          # EXIF 회전이 적용된 RGB
    face_box: tuple[int, int, int, int]   # x, y, w, h


def decode_image(data: bytes, mime_type: str,
                 config: InputQualityConfig,
                 allowed_mime: tuple[str, ...]) -> tuple[Image.Image | None,
                                                         QualityReport | None]:
    """바이트를 디코드하고 기본 조건만 확인한다. 실패하면 사유를 돌려준다."""
    if mime_type not in allowed_mime:
        return None, QualityReport(passed=False,
                                   reason_code=ReasonCode.UNSUPPORTED_MIME)
    try:
        image = Image.open(io.BytesIO(data))
        # 요청마다 크기를 검사한다. PIL 전역 설정을 변경하면 동시 요청끼리
        # 다른 상한을 복원할 수 있으므로 디코딩 전에 헤더의 크기로 거절한다.
        if image.width * image.height > config.max_image_pixels:
            return None, QualityReport(passed=False,
                                       reason_code=ReasonCode.INVALID_IMAGE)
        image.load()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return None, QualityReport(passed=False,
                                   reason_code=ReasonCode.INVALID_IMAGE)

    # 휴대폰 사진은 EXIF 회전이 흔하다. 검출 전에 적용하지 않으면 얼굴을 놓친다.
    image = ImageOps.exif_transpose(image).convert("RGB")

    if min(image.size) < config.min_image_side:
        return None, QualityReport(
            passed=False, reason_code=ReasonCode.IMAGE_TOO_SMALL,
            metrics={"min_side": float(min(image.size))})
    return image, None


def _detect_faces(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    face_cascade, _ = _cascades()
    found = face_cascade.detectMultiScale(
        gray, scaleFactor=1.1, minNeighbors=5, minSize=(60, 60))
    return [tuple(int(v) for v in box) for box in found]


def _blur_variance(gray: np.ndarray) -> float:
    """라플라시안 분산. 초점이 맞을수록 고주파 성분이 많아 값이 커진다."""
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _estimate_pose(gray_face: np.ndarray) -> tuple[float, float] | None:
    """눈 두 개로 roll(기울기)과 yaw(좌우 회전)를 근사한다.

    roll은 두 눈을 잇는 선의 각도다. yaw는 두 눈의 중점이 얼굴 박스 가로 중앙에서
    얼마나 벗어났는지로 근사한다. 옆을 볼수록 눈이 한쪽으로 몰린다.
    눈을 두 개 못 찾으면 판정을 포기하고 None을 돌려준다(통과 처리).
    """
    _, eye_cascade = _cascades()
    eyes = eye_cascade.detectMultiScale(gray_face, scaleFactor=1.1,
                                        minNeighbors=6, minSize=(16, 16))
    if len(eyes) < 2:
        return None
    # 위쪽 두 개를 눈으로 본다(입·콧구멍 오검출 배제).
    eyes = sorted(eyes, key=lambda e: e[1])[:2]
    centers = sorted(((x + w / 2, y + h / 2) for x, y, w, h in eyes))
    (lx, ly), (rx, ry) = centers

    roll = float(np.degrees(np.arctan2(ry - ly, rx - lx)))
    face_w = gray_face.shape[1]
    eye_mid_x = (lx + rx) / 2
    offset = (eye_mid_x - face_w / 2) / (face_w / 2)   # -1 ~ 1
    # 정면에서 벗어난 비율을 각도로 환산한다. 45도를 최대 편차로 본 선형 근사.
    yaw = float(abs(offset) * 45.0)
    return abs(roll), yaw


def check_face_image(image: Image.Image,
                     config: InputQualityConfig) -> tuple[DecodedFace | None,
                                                          QualityReport]:
    """얼굴 수·크기·흐림·포즈를 검사한다."""
    rgb = np.asarray(image)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    faces = _detect_faces(gray)
    metrics: dict[str, float] = {"face_count": float(len(faces))}

    if not faces:
        return None, QualityReport(passed=False,
                                   reason_code=ReasonCode.FACE_NOT_DETECTED,
                                   metrics=metrics)
    if len(faces) > config.max_faces:
        return None, QualityReport(passed=False,
                                   reason_code=ReasonCode.MULTIPLE_FACES,
                                   metrics=metrics)

    x, y, w, h = max(faces, key=lambda b: b[2] * b[3])
    short_side = min(image.size)
    face_ratio = min(w, h) / short_side
    metrics["face_ratio"] = float(face_ratio)

    if face_ratio < config.min_face_ratio:
        return None, QualityReport(passed=False,
                                   reason_code=ReasonCode.FACE_TOO_SMALL,
                                   metrics=metrics)

    # 흐림은 얼굴 영역만 본다. 배경이 흐린 인물사진을 불합격시키지 않기 위함이다.
    face_gray = gray[y:y + h, x:x + w]
    blur = _blur_variance(face_gray)
    metrics["blur_variance"] = blur
    if blur < config.min_blur_variance:
        return None, QualityReport(passed=False,
                                   reason_code=ReasonCode.IMAGE_BLURRY,
                                   metrics=metrics)

    pose = _estimate_pose(face_gray)
    if pose is not None:
        roll, yaw = pose
        metrics["roll_deg"] = roll
        metrics["yaw_deg"] = yaw
        if roll > config.max_roll_deg or yaw > config.max_yaw_deg:
            return None, QualityReport(passed=False,
                                       reason_code=ReasonCode.INVALID_FACE_POSE,
                                       metrics=metrics)

    return DecodedFace(image=image, face_box=(x, y, w, h)), QualityReport(
        passed=True, metrics=metrics)


def validate(data: bytes, mime_type: str, config: InputQualityConfig,
             allowed_mime: tuple[str, ...]) -> tuple[DecodedFace | None,
                                                     QualityReport]:
    """디코드 + 품질 검사를 한 번에. 라우트에서 쓰는 진입점."""
    image, failure = decode_image(data, mime_type, config, allowed_mime)
    if failure is not None:
        return None, failure
    assert image is not None
    return check_face_image(image, config)
