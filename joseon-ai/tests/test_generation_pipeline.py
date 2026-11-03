"""생성 파이프라인과 프리셋·출력검사 (가이드 §2, §3)."""
from __future__ import annotations

import itertools
import time

import pytest
from PIL import Image

from app.config import OutputQualityConfig, Settings
from app.queue import JobStore
from app.schemas import JobStatus, QualityReport, ReasonCode
from app.services import output_quality
from app.services.generator import (GenerationError, StubGenerator,
                                    build_generator)
from app.services.preset_registry import (BackgroundId, CostumeId, UnknownBackgroundError,
                                          UnknownCostumeError, UnknownPresetError,
                                          UnknownStyleError, get_preset, list_backgrounds,
                                          list_costumes, list_presets, list_styles, resolve,
                                          verify_assets)
from app.workers.gpu_worker import GpuWorker


# ------------------------------------------------------------------ 프리셋

def test_registered_selections_match_spec_v04():
    """명세서 v0.4 표 1-8·1-9·1-10의 배경 7종·의상 8종·화풍 3종이 등록돼 있다."""
    assert list_backgrounds() == ["PALACE_COURTYARD", "PALACE_GATE", "THRONE_HALL", "HANOK_ALLEY",
                                  "DOL", "CHORYE", "HWANGAP"]
    assert list_costumes() == ["NAVY_ROBE_GAT", "RED_ROBE_GACHE", "DOL_MALE", "DOL_FEMALE",
                               "CHORYE_MALE", "CHORYE_FEMALE", "HWANGAP_MALE", "HWANGAP_FEMALE"]
    assert list_styles() == ["REALISTIC", "ORIENTAL_PAINTING", "ANIMATION"]


def test_every_combination_resolves():
    """배경·의상·화풍은 독립 선택이라 모든 조합이 유효하다(명세 2.2절)."""
    for bg, costume, style in itertools.product(list_backgrounds(), list_costumes(),
                                                list_styles()):
        preset = resolve(bg, costume, style, allow_pending=True)
        assert preset.background_id.value == bg and preset.costume_id.value == costume
        assert preset.style_id == style
        assert preset.costume_path.exists() and preset.background_path.exists()
        assert "{placement}" not in preset.prompt


def test_resolve_checks_background_then_costume_then_style():
    """명세 1.5절: 처음 틀린 값 하나만 알린다."""
    with pytest.raises(UnknownBackgroundError):
        resolve("NOPE", "NOPE", "NOPE")
    with pytest.raises(UnknownCostumeError):
        resolve("PALACE_COURTYARD", "NOPE", "NOPE")
    with pytest.raises(UnknownStyleError):
        resolve("PALACE_COURTYARD", "NAVY_ROBE_GAT", "NOPE")


def test_costume_selects_prompt():
    """본문 프롬프트는 의상이 정한다(돌복 → 아기, 환갑 → 60세, 초례 → 의례, 그 외 기본)."""
    assert resolve("DOL", "DOL_MALE", "REALISTIC").prompt_id == "JOSEON_DOL_CHILD_V2"
    assert resolve("HWANGAP", "HWANGAP_FEMALE", "REALISTIC").prompt_id == "JOSEON_HWANGAP_V1"
    assert resolve("CHORYE", "CHORYE_MALE", "REALISTIC").prompt_id == "JOSEON_CEREMONY_V1"
    assert resolve("PALACE_GATE", "NAVY_ROBE_GAT", "REALISTIC").prompt_id == "JOSEON_ROYAL_PORTRAIT_V3"
    # 의례 의상을 궁궐 배경에 입혀도 의상의 프롬프트를 따르고 배치 문구는 배경을 따른다.
    mixed = resolve("PALACE_COURTYARD", "DOL_FEMALE", "REALISTIC")
    assert mixed.prompt_id == "JOSEON_DOL_CHILD_V2" and "stone path" in mixed.prompt


def test_legacy_preset_aliases():
    """구 preset_id 별칭(명세 v0.4 표 1-11)은 스크립트용으로만 남고 조합이 겹치지 않는다."""
    presets = list_presets()
    assert {"JOSEON_MALE_001", "JOSEON_FEMALE_001"} <= set(presets)
    assert {"DOL_MALE", "DOL_FEMALE", "CHORYE_MALE", "CHORYE_FEMALE",
            "HWANGAP_MALE", "HWANGAP_FEMALE"} <= set(presets)
    combos = {(get_preset(p).costume_id, get_preset(p).background_id) for p in presets}
    assert len(combos) == len(presets)
    # 의례 프리셋은 의례마다 배경 1장을 남/여 의상이 공유한다.
    for name in ("DOL", "CHORYE", "HWANGAP"):
        male, female = get_preset(f"{name}_MALE"), get_preset(f"{name}_FEMALE")
        assert male.background_id is female.background_id is BackgroundId[name]
        assert male.costume_path != female.costume_path


def test_spec_example_presets_use_palace_courtyard():
    male = get_preset("JOSEON_MALE_001")
    female = get_preset("JOSEON_FEMALE_001")
    assert male.costume_id is CostumeId.NAVY_ROBE_GAT
    assert female.costume_id is CostumeId.RED_ROBE_GACHE
    assert male.background_id is female.background_id is BackgroundId.PALACE_COURTYARD


def test_prompts_have_no_gendered_words():
    """의상은 성별과 무관하게 고르므로 프롬프트가 성별을 단정하지 않는다."""
    from app.services.preset_registry import list_styles

    gendered = {"man", "woman", "he", "she", "him", "her", "his", "hers"}
    for preset_id, style_id in itertools.product(list_presets(), list_styles()):
        preset = get_preset(preset_id, style_id=style_id)
        for prompt in (preset.prompt, preset.costume_prompt, preset.scene_prompt):
            words = set(prompt.lower().replace(".", " ").replace(",", " ")
                        .replace(":", " ").split())
            assert not words & gendered, (preset_id, words & gendered)


def test_costume_selects_costume_image_only():
    navy = get_preset("JOSEON_MALE_001")
    red = get_preset("JOSEON_FEMALE_001")
    assert navy.costume_path != red.costume_path
    assert navy.background_path == red.background_path
    assert navy.prompt == red.prompt


def test_background_selects_image_and_placement():
    presets = [get_preset(f"JOSEON_FEMALE_00{i}") for i in range(1, 5)]
    # JOSEON_* 4종은 궁궐 배경 4종을 하나씩 쓴다(의례 배경 3종은 별도 프리셋).
    assert len({p.background_path for p in presets}) == 4
    assert len({p.prompt for p in presets}) == 4
    assert all(p.costume_path == presets[0].costume_path for p in presets)
    # 돌길이 없는 배경에 돌길을 지시하지 않는다.
    alley = get_preset("JOSEON_MALE_004")
    assert alley.background_id is BackgroundId.HANOK_ALLEY
    assert "stone path" not in alley.prompt


def test_preset_assets_exist():
    assert verify_assets() == [], "프리셋 자산 파일이 누락됐습니다"


def test_preset_carries_fixed_prompt():
    preset = get_preset("JOSEON_MALE_001")
    assert preset.costume_path.exists()
    assert preset.background_path.exists()
    # 프롬프트는 서버가 들고 있고 클라이언트가 바꿀 수 없다(§2.1).
    # image 1/2/3 번호가 compose_scene의 입력 순서와 맞아야 한다.
    assert "image 1" in preset.prompt and "image 3" in preset.prompt
    # 얼굴 고정 문구가 맨 뒤에 있어야 한다(뒤쪽 문장이 더 세게 반영된다).
    assert preset.prompt.rstrip().endswith("recognises them instantly.")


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
    preset = resolve("PALACE_COURTYARD", "RED_ROBE_GACHE", "REALISTIC")
    output = StubGenerator().generate(Image.new("RGB", (200, 260), (220, 180, 160)),
                                      preset)
    assert output.image.size == Image.open(preset.background_path).size
    assert output.meta["background_id"] == "PALACE_COURTYARD"
    assert output.meta["costume_id"] == "RED_ROBE_GACHE"


def test_diffusion_generator_is_configured():
    """실제 generator가 연결돼 있고 파라미터가 환경변수로 조절된다.

    모델 적재에 수십 초와 VRAM이 필요하므로 여기서는 생성을 돌리지 않는다. 실제
    추론은 scripts/smoke_generate.py로 따로 확인한다.
    """
    generator = build_generator(use_stub=False)
    assert generator.steps > 0
    assert generator.seed >= 0
    assert 0.0 < generator.person_height <= 1.0


@pytest.mark.parametrize("mode", ["compose", "composite", "twopass"])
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
    monkeypatch.setattr(pipeline, "place_in_scene", place_on_background)
    # Stage 0도 모델을 부르므로 막는다. 안 막으면 테스트가 실제 모델을 내려받는다.
    monkeypatch.setattr(pipeline, "remove_accessories", lambda face, **kwargs: face)

    output = build_generator(use_stub=False).generate(
        Image.new("RGB", (32, 48)), get_preset(preset_id))
    assert output.image is (generated if mode == "compose" else composed)


@pytest.mark.parametrize("stage0", [True, False])
def test_stage0_runs_before_compose(monkeypatch, stage0):
    """Stage 0가 켜져 있으면 편집본이 compose에 들어가고, 꺼져 있으면 호출되지 않는다."""
    from app.services import pipeline

    monkeypatch.setenv("JOSEON_MODE", "compose")
    monkeypatch.setattr(pipeline, "STAGE0", stage0)
    original = Image.new("RGB", (32, 48), (10, 20, 30))
    edited = Image.new("RGB", (32, 48), (90, 90, 90))
    seen = {}

    def remove_accessories(face, *, steps, seed):
        seen["face"] = face
        seen["steps"] = steps
        return edited

    def compose_scene(*, face, **kwargs):
        seen["composed_with"] = face
        return Image.new("RGB", (32, 48))

    monkeypatch.setattr(pipeline, "remove_accessories", remove_accessories)
    monkeypatch.setattr(pipeline, "compose_scene", compose_scene)

    generator = build_generator(use_stub=False)
    output = generator.generate(original, get_preset("JOSEON_MALE_001"))

    assert output.meta["stage0"] == str(stage0)
    assert output.meta["prompt_id"] == "JOSEON_ROYAL_PORTRAIT_V3"
    if stage0:
        assert seen["face"] is original
        # 생성과 같은 스텝 수를 써야 Lightning LoRA를 다시 올리지 않는다.
        assert seen["steps"] == generator.steps
        assert seen["composed_with"] is edited
    else:
        assert "face" not in seen
        assert seen["composed_with"] is original


def test_unknown_mode_fails_at_startup(monkeypatch):
    monkeypatch.setenv("JOSEON_MODE", "twopas")
    with pytest.raises(ValueError):
        build_generator(use_stub=False)


def test_twopass_prompt_matches_background():
    preset = get_preset("JOSEON_FEMALE_004")
    assert preset.scene_prompt.startswith(
        "Use image 1 as the scene. The person from image 2 stands on the dirt road")
    assert "image 3" not in preset.scene_prompt    # 2단계 입력은 [배경, 인물] 두 장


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
    assert output.meta["costume_id"] == "NAVY_ROBE_GAT"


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
            background_id="PALACE_COURTYARD", costume_id="NAVY_ROBE_GAT",
            style_id="REALISTIC",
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
            background_id="PALACE_COURTYARD", costume_id="NAVY_ROBE_GAT",
            style_id="REALISTIC",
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


# ------------------------------------------------------------------ 화풍

def test_styles_registered_and_api_requires_style():
    from app.schemas import GenerationRequest
    from app.services.preset_registry import DEFAULT_STYLE_ID

    assert list_styles() == ["REALISTIC", "ORIENTAL_PAINTING", "ANIMATION"]
    assert DEFAULT_STYLE_ID == "REALISTIC"
    # 명세 v0.4: 세 ID는 모두 필수. API 스키마에 숨은 기본값이 없어야 한다.
    for name in ("background_id", "costume_id", "style_id"):
        assert GenerationRequest.model_fields[name].is_required(), name
    assert get_preset("JOSEON_MALE_001").style_id == DEFAULT_STYLE_ID


def test_unknown_style_rejected():
    from app.services.preset_registry import UnknownStyleError

    with pytest.raises(UnknownStyleError):
        get_preset("JOSEON_MALE_001", style_id="OIL_PAINTING")


def test_all_three_styles_open_and_pending_gate_works(monkeypatch):
    """2026-11-03 결정: 세 화풍 모두 API에서 받는다. 막는 장치(PENDING_STYLE_IDS)는 살아 있어야 한다."""
    from app.services import preset_registry as pr

    assert pr.PENDING_STYLE_IDS == frozenset()
    assert pr.list_registered_styles() == ["REALISTIC", "ORIENTAL_PAINTING", "ANIMATION"]
    for style in pr.list_styles():
        assert resolve("PALACE_COURTYARD", "NAVY_ROBE_GAT", style).style_id == style
    # 다시 막으면 API 경로는 404, allow_pending·get_preset은 통과
    monkeypatch.setattr(pr, "PENDING_STYLE_IDS", frozenset({"ANIMATION"}))
    assert pr.list_registered_styles() == ["REALISTIC", "ORIENTAL_PAINTING"]
    with pytest.raises(pr.UnknownStyleError):
        resolve("PALACE_COURTYARD", "NAVY_ROBE_GAT", "ANIMATION")
    assert resolve("PALACE_COURTYARD", "NAVY_ROBE_GAT", "ANIMATION", allow_pending=True).style_id == "ANIMATION"
    assert get_preset("JOSEON_MALE_001", style_id="ANIMATION").style_id == "ANIMATION"


@pytest.mark.parametrize("preset_id",
                         ["JOSEON_MALE_001", "DOL_MALE", "CHORYE_FEMALE", "HWANGAP_MALE"])
def test_style_clause_sits_before_face_sentence(preset_id):
    """화풍 문단은 얼굴 고정 문장 앞에 들어가고, 얼굴 문장은 여전히 맨 뒤다."""
    from app.services.preset_registry import STYLES

    photo = get_preset(preset_id, style_id="REALISTIC")
    ink = get_preset(preset_id, style_id="ORIENTAL_PAINTING")
    for preset in (photo, ink):
        clause = STYLES[preset.style_id].clause
        for text in (preset.prompt, preset.scene_prompt):
            assert text.count(clause) == 1
            assert text.index(clause) < text.index("the person in image 2")
        assert preset.prompt.rstrip().endswith("instantly.")
    assert "This is a photograph of" in photo.prompt
    assert "This is a picture of" in ink.prompt and "a photograph of" not in ink.prompt
    # 화풍은 본문 프롬프트 ID를 바꾸지 않고, 1단계(의상) 프롬프트는 화풍을 타지 않는다.
    assert ink.prompt_id == photo.prompt_id
    assert ink.costume_prompt == photo.costume_prompt
