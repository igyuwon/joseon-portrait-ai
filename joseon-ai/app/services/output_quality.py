"""결과 이미지 품질·안전성 검사.

가이드 §3.1 출력 단계. 세 가지를 본다.
  - 얼굴이 검출되는가 (사람이 안 나오거나 뭉개진 경우 거름)
  - 입력 얼굴과 같은 사람으로 보이는가 (identity_similarity)
  - 안전성

정체성 유사도는 전용 얼굴 임베딩 모델을 쓰는 것이 정석이다. 다만 상업용 라이선스
확인이 필요하고(§8-8) 모델 선정이 아직인 상태라, 여기서는 **외부 모델 없이 계산되는
대리 지표**를 쓴다. 얼굴 영역을 같은 크기로 정규화한 뒤 그레이스케일 히스토그램
상관과 구조적 유사도를 섞어서 0~1로 만든다.

이 값은 "같은 사람인지"를 제대로 재지 못한다. 조명·각도에 민감하고 다른 사람도 높게
나올 수 있다. 임계값 확정 전까지의 **자리표시자**이며, §9 "결과품질 수치"에서 실제
임베딩 모델로 교체하는 것을 전제로 한다. 교체 시 identity_similarity만 바꾸면 된다.
"""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from ..config import OutputQualityConfig
from ..schemas import OutputQualityReport, ReasonCode
from .input_quality import _detect_faces   # 같은 검출기를 써서 기준을 맞춘다


def _largest_face(image: Image.Image) -> tuple[int, int, int, int] | None:
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    faces = _detect_faces(gray)
    if not faces:
        return None
    return max(faces, key=lambda b: b[2] * b[3])


def _normalised_face(image: Image.Image, box: tuple[int, int, int, int],
                     size: int = 128) -> np.ndarray:
    x, y, w, h = box
    crop = image.crop((x, y, x + w, y + h)).resize((size, size), Image.LANCZOS)
    gray = cv2.cvtColor(np.asarray(crop), cv2.COLOR_RGB2GRAY)
    # 조명 차이를 줄이기 위해 히스토그램 평활화를 거친다.
    return cv2.equalizeHist(gray)


def identity_similarity(source: Image.Image,
                        source_box: tuple[int, int, int, int],
                        result: Image.Image,
                        result_box: tuple[int, int, int, int]) -> float:
    """0~1 대리 유사도. 실제 임베딩 모델로 교체 예정(위 주석 참고)."""
    a = _normalised_face(source, source_box)
    b = _normalised_face(result, result_box)

    hist_a = cv2.calcHist([a], [0], None, [64], [0, 256])
    hist_b = cv2.calcHist([b], [0], None, [64], [0, 256])
    cv2.normalize(hist_a, hist_a)
    cv2.normalize(hist_b, hist_b)
    hist_score = float(cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_CORREL))

    af = a.astype(np.float32).ravel()
    bf = b.astype(np.float32).ravel()
    af -= af.mean()
    bf -= bf.mean()
    denom = float(np.linalg.norm(af) * np.linalg.norm(bf)) or 1.0
    pixel_score = float(af @ bf / denom)

    # 두 지표 모두 -1~1이므로 0~1로 접고 평균한다.
    score = ((hist_score + 1) / 2 + (pixel_score + 1) / 2) / 2
    return max(0.0, min(1.0, score))


def check_safety(image: Image.Image) -> bool:
    """안전성 검사 자리표시자.

    가이드 §3.1 UNSAFE_OUTPUT. 실제로는 NSFW 분류기 등을 연결해야 한다. 모델 선정과
    라이선스 확인(§8-8) 전까지는 항상 통과시키되, 호출 지점과 상태 코드 경로는
    미리 만들어 둔다. 그래야 모델만 꽂으면 된다.
    """
    return True


def evaluate(source: Image.Image,
             source_box: tuple[int, int, int, int],
             result: Image.Image,
             config: OutputQualityConfig) -> OutputQualityReport:
    metrics: dict[str, float] = {
        "output_min_side": float(min(result.size)),
    }

    if min(result.size) < config.min_output_side:
        return OutputQualityReport(passed=False,
                                   reason_code=ReasonCode.OUTPUT_QUALITY_LOW,
                                   metrics=metrics, safety_passed=True)

    if not check_safety(result):
        return OutputQualityReport(passed=False,
                                   reason_code=ReasonCode.UNSAFE_OUTPUT,
                                   metrics=metrics, safety_passed=False)

    result_box = _largest_face(result)
    metrics["face_detected"] = float(result_box is not None)
    if result_box is None:
        if config.require_face:
            return OutputQualityReport(passed=False,
                                       reason_code=ReasonCode.OUTPUT_QUALITY_LOW,
                                       metrics=metrics, safety_passed=True)
        return OutputQualityReport(passed=True, metrics=metrics)

    similarity = identity_similarity(source, source_box, result, result_box)
    metrics["identity_similarity"] = similarity
    if similarity < config.min_identity_similarity:
        return OutputQualityReport(passed=False,
                                   reason_code=ReasonCode.IDENTITY_MISMATCH,
                                   metrics=metrics, safety_passed=True)

    return OutputQualityReport(passed=True, metrics=metrics, safety_passed=True)
