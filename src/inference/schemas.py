"""요청·응답 타입과 상태·사유 코드.

가이드 §4.2의 상태표와 §3.1의 실패 코드표를 그대로 enum으로 옮겼다. 서비스 백엔드가
`reason_code`를 기계적으로 파싱하므로 문자열 값을 임의로 바꾸면 안 된다.
"""
from __future__ import annotations

import base64
import binascii
from enum import Enum

from pydantic import BaseModel, Field, field_validator


class JobStatus(str, Enum):
    """가이드 §4.2 작업 상태."""

    QUEUED = "QUEUED"                        # 대기 중 → 로딩 표시
    RUNNING = "RUNNING"                      # 생성 중 → 로딩 표시
    SUCCEEDED = "SUCCEEDED"                  # 합격 → 합성 이미지 표시
    INPUT_REJECTED = "INPUT_REJECTED"        # 입력 미달 → 재촬영
    GENERATION_FAILED = "GENERATION_FAILED"  # 모델 실패 → 기본 결과물
    QUEUE_TIMEOUT = "QUEUE_TIMEOUT"          # 대기열 초과 → 기본 결과물
    GENERATION_TIMEOUT = "GENERATION_TIMEOUT"  # 생성 초과 → 기본 결과물
    OUTPUT_REJECTED = "OUTPUT_REJECTED"      # 결과 미달 → 기본 결과물
    CANCEL_REQUESTED = "CANCEL_REQUESTED"    # 취소 수락 → 결과 노출 금지
    CANCELLED = "CANCELLED"                  # 취소 완료 → 결과 노출 금지

    @property
    def is_terminal(self) -> bool:
        return self not in (JobStatus.QUEUED, JobStatus.RUNNING,
                            JobStatus.CANCEL_REQUESTED)


class ReasonCode(str, Enum):
    """가이드 §3.1 실패 코드."""

    # 입력
    FACE_NOT_DETECTED = "FACE_NOT_DETECTED"
    MULTIPLE_FACES = "MULTIPLE_FACES"
    IMAGE_BLURRY = "IMAGE_BLURRY"
    FACE_TOO_SMALL = "FACE_TOO_SMALL"
    EYES_NOT_DETECTED = "EYES_NOT_DETECTED"
    INVALID_FACE_POSE = "INVALID_FACE_POSE"
    INVALID_IMAGE = "INVALID_IMAGE"
    IMAGE_TOO_SMALL = "IMAGE_TOO_SMALL"
    UNSUPPORTED_MIME = "UNSUPPORTED_MIME"
    # 출력
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    OUTPUT_QUALITY_LOW = "OUTPUT_QUALITY_LOW"
    UNSAFE_OUTPUT = "UNSAFE_OUTPUT"
    # 운영
    UNKNOWN_BACKGROUND = "UNKNOWN_BACKGROUND"
    UNKNOWN_COSTUME = "UNKNOWN_COSTUME"
    UNKNOWN_STYLE = "UNKNOWN_STYLE"
    QUEUE_FULL = "QUEUE_FULL"
    QUEUE_TIMEOUT = "QUEUE_TIMEOUT"
    GENERATION_TIMEOUT = "GENERATION_TIMEOUT"
    GENERATION_ERROR = "GENERATION_ERROR"
    CANCELLED = "CANCELLED"


class ImagePayload(BaseModel):
    """Base64 이미지. 가이드 §4.1 요청/응답 예시 형식."""

    mime_type: str
    data_base64: str

    @field_validator("data_base64")
    @classmethod
    def _valid_base64(cls, value: str) -> str:
        try:
            base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("data_base64가 올바른 Base64가 아닙니다") from exc
        return value

    def decode(self) -> bytes:
        return base64.b64decode(self.data_base64, validate=True)

    @classmethod
    def from_bytes(cls, data: bytes, mime_type: str) -> "ImagePayload":
        return cls(mime_type=mime_type,
                   data_base64=base64.b64encode(data).decode("ascii"))


class GenerationRequest(BaseModel):
    """가이드 §4.1 POST 요청. API 명세서 v0.4(IMG-001)와 같다.

    사용자 사진 1장과 배경·의상·화풍 ID 세 개를 받는다. 관람객 자유 프롬프트 필드는
    두지 않는다. 의상·배경 이미지와 프롬프트는 전부 서버 내부의 승인된 ID로만
    선택된다(§2.1 '중요', §11 완료 정의 첫 항목). 유효값은 preset_registry의
    BackgroundId·CostumeId·STYLES(준비 중 화풍 PENDING_STYLE_IDS 제외)뿐이며, 목록 밖의
    값은 404로 거절한다(routes).
    v0.3까지의 preset_id는 받지 않는다(extra="forbid" → 422).
    """

    face_image: ImagePayload
    background_id: str = Field(min_length=1, max_length=64)
    costume_id: str = Field(min_length=1, max_length=64)
    style_id: str = Field(min_length=1, max_length=64)

    model_config = {"extra": "forbid"}   # 자유 프롬프트 등 임의 필드 주입 차단


class QualityReport(BaseModel):
    passed: bool
    reason_code: ReasonCode | None = None
    # 임계값 조정 근거로 쓸 측정치. 개인정보가 아닌 수치만 담는다(§8-6).
    metrics: dict[str, float] = Field(default_factory=dict)


class OutputQualityReport(QualityReport):
    safety_passed: bool = True


class GenerationAccepted(BaseModel):
    """POST 수락 응답."""

    job_id: str
    status: JobStatus
    reason_code: ReasonCode | None = None


class GenerationResult(BaseModel):
    """GET 조회 응답."""

    job_id: str
    status: JobStatus
    reason_code: ReasonCode | None = None
    input_quality: QualityReport | None = None
    output_quality: OutputQualityReport | None = None
    result: ImagePayload | None = None


class CancelAccepted(BaseModel):
    job_id: str
    status: JobStatus


class HealthResponse(BaseModel):
    """IMG-004. status: ok(접수 가능) / loading(모델 적재 중) / error(적재 실패).

    loading·error일 때는 HTTP 503으로 내보내 로드밸런서·백엔드가 준비 안 된 서버로 요청을
    보내지 않게 한다. 2026-10-20 서비스 요청(기동 시 적재, 적재 전 준비 완료 응답 금지).
    """

    status: str = "ok"
    model_loaded: bool = True
    queued: int
    running: int
    detail: str | None = None


# ---- VM 자원 지표. 챗봇AI 서버(API-I3 표 1-53)와 필드 이름·타입을 맞추느라 이 응답만 camelCase다.
# 필드 이름은 관리자 시스템이 그대로 읽으므로 바꾸면 안 된다. 수집은 system_metrics.py.

class VmCpu(BaseModel):
    cores: int | None                   # VM에 할당된 vCPU 수
    usagePercent: float | None          # CPU 사용률(%)
    loadAverage: list[float] | None     # 1·5·15분 평균 부하


class VmMemory(BaseModel):
    totalBytes: int
    usedBytes: int | None               # 전체 − 사용 가능
    availableBytes: int | None
    usedPercent: float | None


class VmDisk(BaseModel):
    mount: str
    fsType: str
    totalBytes: int
    usedBytes: int
    freeBytes: int
    usedPercent: float | None


class VmDataDisk(BaseModel):
    """서버 데이터 디렉터리가 있는 디스크."""

    path: str
    totalBytes: int
    freeBytes: int
    usedBytes: int
    usedPercent: float | None


class VmMigDevice(BaseModel):
    gpuIndex: int
    deviceIndex: int
    profile: str
    uuid: str | None
    memoryTotalMiB: int | None


class VmGpu(BaseModel):
    index: int
    uuid: str | None
    name: str
    utilizationPercent: int | None      # MIG를 켠 GPU는 드라이버가 값을 주지 않아 null
    memoryTotalMiB: int | None
    memoryUsedMiB: int | None
    memoryUsedPercent: float | None
    temperatureC: int | None
    powerW: float | None
    migMode: bool
    migDevices: list[VmMigDevice]


class VmProcess(BaseModel):
    pid: int
    rssBytes: int
    uptimeSeconds: int


class VmMetricsResponse(BaseModel):
    """VM 자원 지표. 값을 구하지 못한 항목은 null이다."""

    measuredAt: str                     # ISO 8601 (UTC)
    scope: str = "vm"
    cpu: VmCpu
    memory: VmMemory
    disks: list[VmDisk]
    disk: VmDataDisk | None
    gpus: list[VmGpu] | None            # VM에 nvidia-smi가 없으면 null
    process: VmProcess


class ApiError(BaseModel):
    """HTTP 오류. 요청 형식 오류(422)는 FastAPI의 detail 배열을 사용한다."""

    detail: str
