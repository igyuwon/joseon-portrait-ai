"""환경설정.

가이드 §3.1에 따라 품질 임계값은 코드에 하드코딩하지 않고 전부 환경변수로 뺀다.
운영 중 재촬영 빈도나 결과 미달 비율을 보고 조정해야 하는 값들이라, 코드 수정 없이
바꿀 수 있어야 한다. 기본값은 PoC 착수용 초안이며 §9에 따라 데이터로 검증해 확정한다.

환경변수는 모두 JOSEON_ 접두사를 쓴다.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class InputQualityConfig:
    """입력 품질 임계값. 불합격이면 GPU 작업을 시작하지 않는다(가이드 §3.1)."""

    # 얼굴 검출기. "yunet"(기본, OpenCV DNN) 또는 "haar"(2026-11-16 이전 방식). 입력 검사와
    # 출력 검사가 같은 검출기를 쓴다.
    face_detector: str = field(
        default_factory=lambda: os.environ.get("JOSEON_FACE_DETECTOR", "yunet").strip().lower())
    # 얼굴은 정확히 1명. 0명이면 FACE_NOT_DETECTED, 2명 이상이면 MULTIPLE_FACES.
    max_faces: int = field(
        default_factory=lambda: _env_int("JOSEON_MAX_FACES", 1))
    # 얼굴 바운딩박스의 짧은 변이 원본 이미지 짧은 변의 몇 배 이상이어야 하는지.
    min_face_ratio: float = field(
        default_factory=lambda: _env_float("JOSEON_MIN_FACE_RATIO", 0.12))
    # 가장 큰 얼굴 폭 대비 이 비율보다 좁은 검출 박스는 얼굴 수에 세지 않는다
    # (배경 인물·오검출). 2026-11-05 실제 사진에서 오검출은 8~17%, 주인공은 100%.
    min_secondary_face_ratio: float = field(
        default_factory=lambda: _env_float("JOSEON_MIN_SECONDARY_FACE_RATIO", 0.25))
    # 얼굴 영역 라플라시안 분산(짧은 변 256px로 맞춘 뒤 측정, 해상도 무관). 낮을수록
    # 흐리다. 2026-11-05 재보정: 이쪽 실제 사진 7장은 198~1046, 얼굴 폭 0.5% 가우시안 블러는
    # 8~48. 처음 100으로 잡았더니 배포 직후 백엔드 시험 사진이 73.5·99.6으로 거절됐다(피부 보정이
    # 들어간 셀피는 이 대역에 온다) → 블러 대역 바로 위인 60. 그 전의 60은 원본 해상도 그대로 잰
    # 값이라 숫자만 같고 뜻이 다르다(휴대폰 원본이 51~52로 떨어졌다).
    min_blur_variance: float = field(
        default_factory=lambda: _env_float("JOSEON_MIN_BLUR_VARIANCE", 60.0))
    # 좌우 회전(yaw) 허용치(도). 두 눈 간격 대비 코 위치로 근사한다.
    max_yaw_deg: float = field(
        default_factory=lambda: _env_float("JOSEON_MAX_YAW_DEG", 25.0))
    # 화면 내 기울기(roll) 허용치(도). 두 눈을 잇는 선의 각도.
    max_roll_deg: float = field(
        default_factory=lambda: _env_float("JOSEON_MAX_ROLL_DEG", 20.0))
    # 두 눈이 검출되지 않으면 거부할지(EYES_NOT_DETECTED). 선글라스 등으로 눈이
    # 가려진 입력은 모델이 눈을 지어내므로 본인으로 보이지 않는다. 끄면 포즈 판정만
    # 건너뛰고 통과시킨다.
    require_eyes: bool = field(
        default_factory=lambda: _env_bool("JOSEON_REQUIRE_EYES", True))
    # 원본 이미지 최소 해상도(짧은 변).
    min_image_side: int = field(
        default_factory=lambda: _env_int("JOSEON_MIN_IMAGE_SIDE", 480))
    # 디코드 폭탄 방지. 총 픽셀 수 상한.
    max_image_pixels: int = field(
        default_factory=lambda: _env_int("JOSEON_MAX_IMAGE_PIXELS", 40_000_000))


@dataclass(frozen=True)
class OutputQualityConfig:
    """결과 품질 임계값."""

    # 생성 결과에서 얼굴이 검출돼야 한다.
    require_face: bool = field(
        default_factory=lambda: _env_bool("JOSEON_OUTPUT_REQUIRE_FACE", True))
    # 입력 얼굴과의 유사도 하한. 0~1.
    min_identity_similarity: float = field(
        default_factory=lambda: _env_float("JOSEON_MIN_IDENTITY", 0.35))
    # 결과 이미지 최소 해상도(짧은 변).
    min_output_side: int = field(
        default_factory=lambda: _env_int("JOSEON_MIN_OUTPUT_SIDE", 768))
    # 결과 미달 이미지를 서비스에 반환할지. 가이드 §4.1 "안전 기본안"에 따라
    # 기본은 반환하지 않는다. 발주 측과 합의 후 바꿀 수 있도록 설정으로 뺀다.
    return_rejected_image: bool = field(
        default_factory=lambda: _env_bool("JOSEON_RETURN_REJECTED", False))


@dataclass(frozen=True)
class QueueConfig:
    """작업 큐와 시간제한."""

    # 동시에 추론할 작업 수. GPU 1장 기준 1을 권장한다(§9 GPU 자원).
    worker_concurrency: int = field(
        default_factory=lambda: _env_int("JOSEON_WORKER_CONCURRENCY", 1))
    # 모델 한 번 호출로 묶어 처리할 최대 작업 수(배치). 1이면 한 장씩 처리한다. 대기 중인 작업이
    # 이보다 적으면 있는 만큼만 묶는다. VRAM에 맞춰 정한다(실측은 README "배치 처리").
    batch_size: int = field(
        default_factory=lambda: _env_int("JOSEON_BATCH_SIZE", 1))
    # 첫 작업을 꺼낸 뒤 배치를 더 채우려고 기다리는 시간(초). 0이면 그 순간 대기 중인 것만 묶는다.
    batch_wait_sec: float = field(
        default_factory=lambda: _env_float("JOSEON_BATCH_WAIT_SEC", 0.0))
    # 대기열 최대 길이. 넘으면 접수 거부(429).
    max_queue_size: int = field(
        default_factory=lambda: _env_int("JOSEON_MAX_QUEUE_SIZE", 32))
    # 큐에서 대기할 수 있는 최대 시간(초). 초과 시 QUEUE_TIMEOUT.
    queue_timeout_sec: float = field(
        default_factory=lambda: _env_float("JOSEON_QUEUE_TIMEOUT_SEC", 180.0))
    # 생성 자체의 최대 시간(초). 초과 시 GENERATION_TIMEOUT.
    generation_timeout_sec: float = field(
        default_factory=lambda: _env_float("JOSEON_GENERATION_TIMEOUT_SEC", 300.0))
    # 완료된 작업을 메모리에 두는 시간(초). 지나면 결과 바이트를 폐기한다(§4.3).
    result_ttl_sec: float = field(
        default_factory=lambda: _env_float("JOSEON_RESULT_TTL_SEC", 600.0))
    # 결과를 한 번 반환한 뒤 즉시 폐기할지. 일회성 조회 정책(§9 결과 보유).
    discard_after_fetch: bool = field(
        default_factory=lambda: _env_bool("JOSEON_DISCARD_AFTER_FETCH", True))


@dataclass(frozen=True)
class SecurityConfig:
    """인증·요청 제한."""

    # 서비스 백엔드만 호출한다(§8-1). 비어 있으면 인증을 끄며 개발 환경 전용이다.
    api_keys: tuple[str, ...] = field(default_factory=lambda: tuple(
        k.strip() for k in os.environ.get("JOSEON_API_KEYS", "").split(",")
        if k.strip()))
    # 업로드 본문 상한(바이트). Base64는 원본보다 약 1.37배 커진다(§8-4).
    max_request_bytes: int = field(
        default_factory=lambda: _env_int("JOSEON_MAX_REQUEST_BYTES", 12 * 1024 * 1024))
    allowed_mime_types: tuple[str, ...] = ("image/jpeg", "image/png")


@dataclass(frozen=True)
class Settings:
    assets_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("JOSEON_ASSETS_DIR", BASE_DIR / "assets")))
    # VM 자원 지표의 disk 항목이 가리키는 "서버 데이터 디렉터리". 이 서버는 이미지를 저장하지
    # 않으므로 기본은 설치 폴더다. 모델이 다른 디스크에 있으면 그 경로로 바꿀 수 있다.
    data_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("JOSEON_DATA_DIR", BASE_DIR)))
    # 실제 GPU 추론 대신 더미 생성기를 쓸지. 테스트와 CI에서 켠다.
    use_stub_generator: bool = field(
        default_factory=lambda: _env_bool("JOSEON_STUB_GENERATOR", False))
    input_quality: InputQualityConfig = field(default_factory=InputQualityConfig)
    output_quality: OutputQualityConfig = field(default_factory=OutputQualityConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)


def get_settings() -> Settings:
    """매번 환경변수를 다시 읽는다. 테스트에서 monkeypatch로 바꾸기 쉽다."""
    return Settings()
