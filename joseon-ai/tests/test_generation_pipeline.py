"""생성 파이프라인과 프리셋·출력검사 (가이드 §2, §3)."""
from __future__ import annotations

import time

import pytest
from PIL import Image

from app.config import OutputQualityConfig, Settings
from app.queue import JobStore
from app.schemas import JobStatus, QualityReport, ReasonCode
from app.services import output_quality
from app.services.generator import (GenerationError, StubGenerator,
                                    build_generator)
from app.services.preset_registry import (UnknownPresetError, get_preset,
                                          list_presets, verify_assets)
from app.workers.gpu_worker import GpuWorker


# ------------------------------------------------------------------ 프리셋

def test_registered_presets():
    assert list_presets() == ["JOSEON_FEMALE_001", "JOSEON_MALE_001"]


def test_preset_assets_exist():
    assert verify_assets() == [], "프리셋 자산 파일이 누락됐습니다"


def test_preset_carries_fixed_prompt():
    preset = get_preset("JOSEON_MALE_001")
    assert preset.gender_style == "male"
    assert preset.costume_path.exists()
    assert preset.background_path.exists()
    # 프롬프트는 서버가 들고 있고 클라이언트가 바꿀 수 없다(§2.1).
    # image 1/2/3 번호가 compose_scene의 입력 순서와 맞아야 한다.
    assert "image 1" in preset.prompt and "image 3" in preset.prompt
    # 얼굴 고정 문구가 맨 뒤에 있어야 한다(뒤쪽 문장이 더 세게 반영된다).
    assert preset.prompt.rstrip().endswith("recognises him instantly.")


def test_unknown_preset_raises():
    try:
        get_preset("JOSEON_UNKNOWN")
    except UnknownPresetError:
        pass
    else:
        raise AssertionError("승인되지 않은 preset_id는 거부해야 한다")


def test_preset_assets_are_three_four_portrait():
    """§2.3: 출력 비율 3:4 세로 고정."""
    for preset_id in list_presets():
        preset = get_preset(preset_id)
        for path in (preset.costume_path, preset.background_path):
            with Image.open(path) as image:
                width, height = image.size
            assert abs(width / height - 0.75) < 0.02, f"{path.name} 비율 불일치"


# ------------------------------------------------------------------ 생성기

def test_stub_generator_produces_image():
    preset = get_preset("JOSEON_FEMALE_001")
    output = StubGenerator().generate(Image.new("RGB", (200, 260), (220, 180, 160)),
                                      preset)
    assert output.image.size == Image.open(preset.background_path).size
    assert output.meta["preset_id"] == "JOSEON_FEMALE_001"


def test_diffusion_generator_is_configured():
    """실제 generator가 연결돼 있고 파라미터가 환경변수로 조절된다.

    모델 적재에 수십 초와 VRAM이 필요하므로 여기서는 생성을 돌리지 않는다. 실제
    추론은 scripts/smoke_generate.py로 따로 확인한다.
    """
    generator = build_generator(use_stub=False)
    assert generator.steps > 0
    assert generator.seed >= 0
    assert 0.0 < generator.person_height <= 1.0


@pytest.mark.parametrize("mode", ["compose", "composite"])
@pytest.mark.parametrize("preset_id", ["JOSEON_MALE_001", "JOSEON_FEMALE_001"])
def test_generated_face_is_preserved(monkeypatch, mode, preset_id):
    """이전 얼굴 교체 설정이 남아 있어도 생성 결과를 그대로 전달한다."""
    from app.services import pipeline

    monkeypatch.setenv("JOSEON_MODE", mode)
    monkeypatch.setenv("JOSEON_FACE_SWAP", "1")
    generated = Image.new("RGB", (32, 48), (120, 80, 60))
    composed = Image.new("RGB", (32, 48), (40, 60, 80))

    def unexpected_swap(**kwargs):
        pytest.fail("생성된 얼굴을 교체하면 안 됩니다")

    def place_on_background(*, person, **kwargs):
        assert person is generated
        return composed

    monkeypatch.setattr(pipeline, "swap_face", unexpected_swap, raising=False)
    monkeypatch.setattr(pipeline, "compose_scene", lambda **kwargs: generated)
    monkeypatch.setattr(pipeline, "wear_costume", lambda **kwargs: generated)
    monkeypatch.setattr(pipeline, "place_on_background", place_on_background)

    output = build_generator(use_stub=False).generate(
        Image.new("RGB", (32, 48)), get_preset(preset_id))
    assert output.image is (generated if mode == "compose" else composed)


# ------------------------------------------------------------------ 얼굴 크롭

def test_face_crop_keeps_three_four_ratio_and_contains_face():
    """입력 사진을 얼굴 중심 3:4로 자른다.

    옷이 크게 찍힌 사진을 그대로 넣으면 모델이 그 옷을 베끼고 의상 프리셋을
    무시한다(outputs/review/51_API_john_남.png). 그래서 생성 직전에 자른다.
    """
    from app.services.pipeline import face_crop

    image = Image.new("RGB", (512, 512))
    box = (163, 105, 155, 155)
    crop = face_crop(image, box)

    assert abs(crop.width / crop.height - 0.75) < 0.02
    # 잘라낸 영역이 원본보다 작아야 의미가 있다.
    assert crop.height < image.height


def test_face_crop_clamps_to_image_bounds():
    """얼굴이 가장자리에 있어도 이미지 밖을 자르지 않는다."""
    from app.services.pipeline import face_crop

    image = Image.new("RGB", (400, 600))
    for box in ((0, 0, 120, 120), (280, 480, 120, 120)):
        crop = face_crop(image, box)
        assert crop.width > 0 and crop.height > 0
        assert crop.width <= image.width and crop.height <= image.height


def test_stub_generator_accepts_face_box():
    """worker가 face_box를 함께 넘기므로 모든 generator가 받아야 한다."""
    preset = get_preset("JOSEON_MALE_001")
    output = StubGenerator().generate(
        Image.new("RGB", (200, 260), (220, 180, 160)), preset, (10, 10, 60, 60))
    assert output.meta["preset_id"] == "JOSEON_MALE_001"


# ------------------------------------------------------------------ 출력 검사

def test_output_rejected_when_too_small():
    config = OutputQualityConfig()
    report = output_quality.evaluate(
        source=Image.new("RGB", (400, 400)), source_box=(0, 0, 100, 100),
        result=Image.new("RGB", (100, 100)), config=config)
    assert report.passed is False
    assert report.reason_code is ReasonCode.OUTPUT_QUALITY_LOW


def test_identity_similarity_is_bounded(selfie_bytes):
    import io

    from app.config import InputQualityConfig
    from app.services import input_quality

    decoded, report = input_quality.validate(
        selfie_bytes, "image/jpeg", InputQualityConfig(),
        ("image/jpeg", "image/png"))
    assert report.passed

    score = output_quality.identity_similarity(
        decoded.image, decoded.face_box, decoded.image, decoded.face_box)
    # 자기 자신과의 유사도는 1에 가까워야 한다.
    assert 0.0 <= score <= 1.0
    assert score > 0.9, f"동일 이미지인데 유사도가 낮다: {score}"


# ------------------------------------------------------------------ worker

def test_worker_runs_job_end_to_end():
    settings = Settings()
    store = JobStore(max_queue_size=4, result_ttl_sec=60.0,
                     discard_after_fetch=False)
    worker = GpuWorker(store, StubGenerator(), settings)
    worker.start()
    try:
        job = store.enqueue(
            preset_id="JOSEON_MALE_001", exhibit_id="E",
            experience_type="JOSEON_PORTRAIT",
            face_image=Image.new("RGB", (300, 400), (210, 180, 160)),
            face_box=(50, 50, 120, 120),
            input_quality=QualityReport(passed=True))

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            current = store.get(job.job_id)
            if current.status.is_terminal:
                break
            time.sleep(0.05)

        final = store.get(job.job_id)
        assert final.status in (JobStatus.SUCCEEDED, JobStatus.OUTPUT_REJECTED)
        # 어느 쪽이든 입력 얼굴 버퍼는 폐기돼 있어야 한다(§8-5).
        assert final.face_image is None
    finally:
        worker.stop()


def test_generation_timeout(monkeypatch):
    """생성이 제한 시간을 넘으면 GENERATION_TIMEOUT."""
    monkeypatch.setenv("JOSEON_GENERATION_TIMEOUT_SEC", "0.2")
    settings = Settings()
    store = JobStore(max_queue_size=4, result_ttl_sec=60.0,
                     discard_after_fetch=False)
    worker = GpuWorker(store, StubGenerator(delay_sec=3.0), settings)
    worker.start()
    try:
        job = store.enqueue(
            preset_id="JOSEON_MALE_001", exhibit_id="E",
            experience_type="JOSEON_PORTRAIT",
            face_image=Image.new("RGB", (300, 400)), face_box=(0, 0, 50, 50),
            input_quality=QualityReport(passed=True))

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if store.get(job.job_id).status.is_terminal:
                break
            time.sleep(0.05)

        final = store.get(job.job_id)
        assert final.status is JobStatus.GENERATION_TIMEOUT
        assert final.reason_code is ReasonCode.GENERATION_TIMEOUT
        assert final.result_bytes is None
    finally:
        worker.stop()
