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
import threading
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from ..config import InputQualityConfig
from ..schemas import QualityReport, ReasonCode

# cascade는 스레드마다 한 벌씩 둔다. OpenCV CascadeClassifier는 스레드 안전하지
# 않아서, API threadpool의 입력 검사와 worker 스레드의 출력 검사가 같은 객체로
# detectMultiScale을 동시에 부르면 getScaleData 단언 오류로 죽는다(2026-10-29).
# 분류기 하나는 1MB 안팎이라 스레드 수만큼 복제해도 부담이 없고, 잠금과 달리
# 입력 검사가 앞 작업의 출력 검사를 기다리지 않는다.
_local = threading.local()


def _cascades() -> tuple[cv2.CascadeClassifier, cv2.CascadeClassifier]:
    if getattr(_local, "face_cascade", None) is None:
        base = cv2.data.haarcascades
        _local.face_cascade = cv2.CascadeClassifier(
            base + "haarcascade_frontalface_default.xml")
        _local.eye_cascade = cv2.CascadeClassifier(base + "haarcascade_eye.xml")
    return _local.face_cascade, _local.eye_cascade


def _eye_cascades() -> list[list[cv2.CascadeClassifier]]:
    """눈 분류기를 시도 순서대로. 앞 단계에서 한 쌍을 찾으면 뒤는 돌지 않는다.

    1. 기본 눈 분류기
    2. 안경용 눈 분류기 — 안경 쓴 얼굴, 웃어서 가늘어진 눈
    3. 왼눈·오른눈 분류기 한 쌍 — 챙 그늘 등으로 한쪽 눈의 대비가 낮을 때
    """
    _, eye_cascade = _cascades()
    if getattr(_local, "eye_cascade_passes", None) is None:
        base = cv2.data.haarcascades
        _local.eye_cascade_passes = [
            [eye_cascade],
            [cv2.CascadeClassifier(base + "haarcascade_eye_tree_eyeglasses.xml")],
            [cv2.CascadeClassifier(base + "haarcascade_lefteye_2splits.xml"),
             cv2.CascadeClassifier(base + "haarcascade_righteye_2splits.xml")],
        ]
    return _local.eye_cascade_passes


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


# 얼굴 검출은 긴 변을 이 크기로 줄인 사본에서 한다. 휴대폰 원본(2500px대)을 그대로 넣으면
# Haar 분류기가 60px 창으로 훑으며 머리카락·옷 주름에서 96~356px짜리 가짜 얼굴을 함께 찾아
# MULTIPLE_FACES로 오거절했다(2026-11-05, 실제 사진 4장 중 3장). 1280px로 줄이면 같은 사진이
# 전부 1개로 잡힌다. 박스 좌표는 원본 크기로 되돌려 돌려준다.
_DETECT_MAX_SIDE = 1280
# 흐림 측정은 얼굴 영역의 짧은 변을 이 크기로 맞춘 뒤 한다. 라플라시안 분산은 해상도에 따라
# 달라서(같은 사진이 원본 244 → 1/4 축소 692) 원본 그대로 재면 휴대폰 원본이 불리했다.
_BLUR_NORM_SIDE = 256


def _detect_faces(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    face_cascade, _ = _cascades()
    scale = min(1.0, _DETECT_MAX_SIDE / max(gray.shape[:2]))
    small = gray if scale == 1.0 else cv2.resize(
        gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    found = face_cascade.detectMultiScale(
        small, scaleFactor=1.1, minNeighbors=5, minSize=(60, 60))
    return [tuple(int(round(v / scale)) for v in box) for box in found]


def _blur_variance(gray: np.ndarray) -> float:
    """라플라시안 분산. 초점이 맞을수록 고주파 성분이 많아 값이 커진다.

    해상도 영향을 없애려고 짧은 변을 _BLUR_NORM_SIDE로 맞춘 뒤 잰다. 실제 사진 7장은
    198~1046, 얼굴 폭의 0.5%만큼 가우시안 블러를 주면 8~48로 떨어진다(2026-11-05).
    """
    h, w = gray.shape[:2]
    if min(h, w) < 2:
        return 0.0
    scale = _BLUR_NORM_SIDE / min(h, w)
    if scale != 1.0:
        gray = cv2.resize(gray, None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


# 눈 검출은 얼굴 박스를 이 폭으로 맞춘 뒤 한다. Haar 눈 분류기는 20px 안팎의 창으로
# 학습돼 있어 얼굴이 작으면(150px대) 눈이 검출 하한에 걸리고, 얼굴이 크면 느리고
# 오검출이 는다. 폭을 고정하면 입력 해상도와 무관하게 같은 조건에서 판정한다.
_EYE_DETECT_WIDTH = 320
# 정면 얼굴 박스에서 눈은 위쪽 20~45% 높이에 있다. 입꼬리(75% 아래)는 좌우로
# 떨어져 있어 눈 쌍으로 오인될 수 있으므로 그 위에서 자른다. 콧구멍은 들어오지만
# 간격이 좁아 _pair_eyes에서 걸러진다.
_EYE_ROI_FRACTION = 0.70


def _pair_eyes(boxes, roi_w: int) -> tuple[tuple[float, float],
                                          tuple[float, float]] | None:
    """검출 박스 가운데 왼눈·오른눈으로 볼 수 있는 한 쌍을 고른다.

    왼쪽 절반과 오른쪽 절반에서 하나씩, 가로 간격이 얼굴 폭의 25~70%이고 높이 차가
    간격의 35% 이내인 조합만 인정한다. 여러 조합이면 가장 수평인 쌍을 쓴다.
    """
    centers = [(x + w / 2, y + h / 2) for x, y, w, h in boxes]
    best = None
    for left in (c for c in centers if c[0] < roi_w / 2):
        for right in (c for c in centers if c[0] >= roi_w / 2):
            dx = right[0] - left[0]
            dy = abs(right[1] - left[1])
            if not (0.25 * roi_w <= dx <= 0.70 * roi_w) or dy > 0.35 * dx:
                continue
            tilt = dy / dx
            if best is None or tilt < best[0]:
                best = (tilt, left, right)
    return None if best is None else (best[1], best[2])


def _find_eyes(gray_face: np.ndarray) -> tuple[tuple[float, float],
                                               tuple[float, float]] | None:
    """얼굴 박스 안에서 두 눈의 중심을 찾는다(박스 기준 좌표). 못 찾으면 None.

    기본 눈 분류기(haarcascade_eye)는 안경 쓴 얼굴, 특히 웃어서 눈이 가늘어진
    얼굴에서 자주 실패한다(assets/john.jpeg가 그 예다). 그래서 실패하면 안경용
    분류기, 그래도 실패하면 왼눈·오른눈 분류기로 다시 찾는다. 검출 전에 국소
    대비 정규화(CLAHE)를 거쳐 모자 챙 그늘에 든 눈의 대비를 올린다. 선글라스처럼
    눈 자체가 가려지면 어느 단계도 찾지 못한다 — 그게 이 함수로 거부하려는 경우다.

    분류기 조합·ROI·minNeighbors는 실제 사진 3장(selfie, won, john)과 액세서리
    합성 조건 7개(outputs/accessories)에서 선글라스만 떨어지고 나머지는 전부
    통과하는 설정 가운데 가장 보수적인(minNeighbors=3) 것을 골랐다.
    """
    h, w = gray_face.shape[:2]
    if w < 8 or h < 8:
        return None
    scale = _EYE_DETECT_WIDTH / w
    roi = gray_face[: max(8, int(h * _EYE_ROI_FRACTION))]
    roi = cv2.resize(roi, None, fx=scale, fy=scale,
                     interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
    roi = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4)).apply(roi)
    roi_w = roi.shape[1]
    min_size = (int(roi_w * 0.10),) * 2
    max_size = (int(roi_w * 0.40),) * 2
    for cascades in _eye_cascades():
        boxes: list[tuple[int, int, int, int]] = []
        for cascade in cascades:
            found = cascade.detectMultiScale(
                roi, scaleFactor=1.1, minNeighbors=3,
                minSize=min_size, maxSize=max_size)
            boxes.extend(tuple(int(v) for v in box) for box in found)
        pair = _pair_eyes(boxes, roi_w)
        if pair is not None:
            (lx, ly), (rx, ry) = pair
            return (lx / scale, ly / scale), (rx / scale, ry / scale)
    return None


def _estimate_pose(eyes: tuple[tuple[float, float], tuple[float, float]],
                   face_w: int) -> tuple[float, float]:
    """눈 두 개로 roll(기울기)과 yaw(좌우 회전)를 근사한다.

    roll은 두 눈을 잇는 선의 각도다. yaw는 두 눈의 중점이 얼굴 박스 가로 중앙에서
    얼마나 벗어났는지로 근사한다. 옆을 볼수록 눈이 한쪽으로 몰린다.
    """
    (lx, ly), (rx, ry) = eyes
    roll = float(np.degrees(np.arctan2(ry - ly, rx - lx)))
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
    if faces:
        # 가장 큰 얼굴보다 훨씬 작은 박스는 주인공이 아니다(배경 인물·오검출). 세지 않는다.
        widest = max(b[2] for b in faces)
        faces = [b for b in faces if b[2] >= config.min_secondary_face_ratio * widest]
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

    # 눈이 둘 다 보여야 한다. 선글라스·손·머리카락 등으로 눈이 가려진 입력은 모델이
    # 눈을 베낄 수 없어 지어낸 눈이 나오거나 가린 물건이 결과에 남는다. 그런 결과는
    # 본인으로 보이지 않으므로 생성 전에 거부한다(outputs/accessories/README.md).
    eyes = _find_eyes(face_gray)
    metrics["eye_count"] = 2.0 if eyes is not None else 0.0
    if eyes is None:
        if config.require_eyes:
            return None, QualityReport(passed=False,
                                       reason_code=ReasonCode.EYES_NOT_DETECTED,
                                       metrics=metrics)
    else:
        roll, yaw = _estimate_pose(eyes, w)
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
