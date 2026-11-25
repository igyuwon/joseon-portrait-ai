"""생성 파이프라인과 프리셋·출력검사 (가이드 §2, §3)."""
from __future__ import annotations

import itertools
import time

import pytest
from PIL import Image

from src.config.settings import OutputQualityConfig, Settings
from src.inference.queue import JobStore
from src.inference.schemas import JobStatus, QualityReport, ReasonCode
from src.inference import output_quality
from src.inference.generator import (GenerationError, StubGenerator,
                                    build_generator)
from src.inference.preset_registry import (BackgroundId, UnknownBackgroundError,
                                          UnknownCostumeError, UnknownPresetError,
                                          UnknownStyleError, get_preset, list_backgrounds,
                                          list_costumes, list_presets, list_styles, resolve,
                                          verify_assets)
from src.inference.gpu_worker import GpuWorker


# ------------------------------------------------------------------ 프리셋

def test_registered_selections():
    """의례 배경 3종·의상 6종·화풍 3종이 등록돼 있다.

    명세서 v0.4 표 1-8·1-9의 궁궐·골목 배경 4종과 포 의상 2종은 2026-11-16 자산과 함께 제거했다.
    """
    assert list_backgrounds() == ["DOL", "CHORYE", "HWANGAP"]
    assert list_costumes() == ["DOL_MALE", "DOL_FEMALE", "CHORYE_MALE", "CHORYE_FEMALE",
                               "HWANGAP_MALE", "HWANGAP_FEMALE"]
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
        resolve("CHORYE", "NOPE", "NOPE")
    with pytest.raises(UnknownStyleError):
        resolve("CHORYE", "CHORYE_MALE", "NOPE")


def test_hwangap_male_has_no_age_or_mat_wording():
    """환갑 남은 60세 지시와 돗자리 문구를 쓰지 않는다. 있으면 사모 대신 갓이 그려진다(2026-11-24).
    환갑 여와, 환갑 배경에 다른 의상을 입힌 경우는 그대로다."""
    male = resolve("HWANGAP", "HWANGAP_MALE", "REALISTIC").prompt
    for word in ("sixty", "elder", "grey hair", "woven mat"):
        assert word not in male, word
    assert "seated behind the banquet table in image 1" in male
    assert "headwear from image 3" in male
    # 초례 남과 같이 끝에 머리쓰개 문장이 붙는다(2026-11-25: 갓 챙 16장 중 1장 → 0장).
    assert male.endswith("Their headwear is the headwear from image 3, in the same shape it has there.")

    female = resolve("HWANGAP", "HWANGAP_FEMALE", "REALISTIC").prompt
    assert female.count("sixty") == 3 and "woven mat" in female
    assert "woven mat" in resolve("HWANGAP", "CHORYE_MALE", "REALISTIC").prompt
    # 다른 배경에서는 그 배경의 배치 문구를 따른다.
    assert "standing at the wedding table" in resolve("CHORYE", "HWANGAP_MALE", "REALISTIC").prompt


def test_realistic_style_does_not_mention_embroidery():
    """실사 문단에 "embroidery"가 있으면 무늬 없는 옷(환갑 남)의 어깨에 자수가 그려진다(2026-11-25)."""
    for costume in ("DOL_MALE", "CHORYE_FEMALE", "HWANGAP_MALE"):
        background = costume.split("_")[0]
        assert "embroidery" not in resolve(background, costume, "REALISTIC").prompt


def test_costume_selects_prompt():
    """본문 프롬프트는 의상이 정한다(돌복 → 아기, 환갑 여 → 60세, 초례·환갑 남 → 의례)."""
    assert resolve("DOL", "DOL_MALE", "REALISTIC").prompt_id == "JOSEON_DOL_CHILD_V2"
    assert resolve("HWANGAP", "HWANGAP_FEMALE", "REALISTIC").prompt_id == "JOSEON_HWANGAP_V1"
    assert resolve("CHORYE", "CHORYE_FEMALE", "REALISTIC").prompt_id == "JOSEON_CEREMONY_V1"
    # 초례 남은 의례 본문 끝에 머리쓰개 문장이 붙는다(사모에 갓 챙이 섞이는 것을 막는다, 2026-11-24).
    groom = resolve("CHORYE", "CHORYE_MALE", "REALISTIC")
    assert groom.prompt_id == "JOSEON_CEREMONY_MALE_V1"
    assert groom.prompt.endswith("Their headwear is the headwear from image 3, in the same shape it has there.")
    assert "Their headwear is" not in resolve("CHORYE", "CHORYE_FEMALE", "REALISTIC").prompt
    # 의상을 다른 의례 배경에 입혀도 의상의 프롬프트를 따르고 배치 문구는 배경을 따른다.
    mixed = resolve("CHORYE", "DOL_FEMALE", "REALISTIC")
    assert mixed.prompt_id == "JOSEON_DOL_CHILD_V2" and "wedding table" in mixed.prompt


def test_legacy_preset_aliases():
    """구 preset_id 별칭(명세 v0.4 표 1-11)은 스크립트용으로만 남고 조합이 겹치지 않는다."""
    presets = list_presets()
    assert set(presets) == {"DOL_MALE", "DOL_FEMALE", "CHORYE_MALE", "CHORYE_FEMALE",
                            "HWANGAP_MALE", "HWANGAP_FEMALE"}
    combos = {(get_preset(p).costume_id, get_preset(p).background_id) for p in presets}
    assert len(combos) == len(presets)
    # 의례 프리셋은 의례마다 배경 1장을 남/여 의상이 공유한다.
    for name in ("DOL", "CHORYE", "HWANGAP"):
        male, female = get_preset(f"{name}_MALE"), get_preset(f"{name}_FEMALE")
        assert male.background_id is female.background_id is BackgroundId[name]
        assert male.costume_path != female.costume_path


def test_prompts_have_no_gendered_words():
    """의상은 성별과 무관하게 고르므로 프롬프트가 성별을 단정하지 않는다."""
    from src.inference.preset_registry import list_styles

    gendered = {"man", "woman", "he", "she", "him", "her", "his", "hers"}
    for preset_id, style_id in itertools.product(list_presets(), list_styles()):
        preset = get_preset(preset_id, style_id=style_id)
        for prompt in (preset.prompt, preset.costume_prompt, preset.scene_prompt):
            words = set(prompt.lower().replace(".", " ").replace(",", " ")
                        .replace(":", " ").split())
            assert not words & gendered, (preset_id, words & gendered)


def test_costume_selects_costume_image_only():
    groom = get_preset("CHORYE_MALE")
    bride = get_preset("CHORYE_FEMALE")
    assert groom.costume_path != bride.costume_path
    assert groom.background_path == bride.background_path
    # 본문은 같고, 초례 남에만 머리쓰개 문장이 끝에 붙는다(2026-11-24).
    assert groom.prompt.startswith(bride.prompt)
    assert groom.prompt[len(bride.prompt):].strip().startswith("Their headwear is the headwear from image 3")


def test_background_selects_image_and_placement():
    presets = [resolve(bg, "CHORYE_FEMALE", "REALISTIC") for bg in list_backgrounds()]
    # 같은 의상이라도 배경마다 이미지와 배치 문구가 다르다.
    assert len({p.background_path for p in presets}) == len(presets)
    assert len({p.prompt for p in presets}) == len(presets)
    assert all(p.costume_path == presets[0].costume_path for p in presets)
    # 그 배경에 없는 상(table)을 지시하지 않는다.
    hwangap = resolve("HWANGAP", "CHORYE_FEMALE", "REALISTIC")
    assert "banquet table" in hwangap.prompt and "wedding table" not in hwangap.prompt


def test_preset_assets_exist():
    assert verify_assets() == [], "프리셋 자산 파일이 누락됐습니다"


def test_preset_carries_fixed_prompt():
    preset = get_preset("CHORYE_FEMALE")
    assert preset.costume_path.exists()
    assert preset.background_path.exists()
    # 프롬프트는 서버가 들고 있고 클라이언트가 바꿀 수 없다(§2.1).
    # image 1/2/3 번호가 compose_scene의 입력 순서와 맞아야 한다.
    assert "image 1" in preset.prompt and "image 3" in preset.prompt
    # 얼굴 고정 문구가 맨 뒤에 있어야 한다(뒤쪽 문장이 더 세게 반영된다).
    assert preset.prompt.rstrip().endswith("recognises them instantly.")
    # 초례 남만 예외: 얼굴 문구 뒤에 머리쓰개 문장 하나가 더 온다(사용자 결정, 2026-11-24).
    groom = get_preset("CHORYE_MALE").prompt
    assert "recognises them instantly. Their headwear is the headwear from image 3" in groom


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
    preset = resolve("CHORYE", "CHORYE_FEMALE", "REALISTIC")
    output = StubGenerator().generate(Image.new("RGB", (200, 260), (220, 180, 160)),
                                      preset)
    assert output.image.size == Image.open(preset.background_path).size
    assert output.meta["background_id"] == "CHORYE"
    assert output.meta["costume_id"] == "CHORYE_FEMALE"


def test_diffusion_generator_is_configured():
    """실제 generator가 연결돼 있고 파라미터가 환경변수로 조절된다.

    모델 적재에 수십 초와 VRAM이 필요하므로 여기서는 생성을 돌리지 않는다. 실제
    추론은 src/inference/smoke_generate.py로 따로 확인한다.
    """
    generator = build_generator(use_stub=False)
    assert generator.steps > 0
    assert generator.seed >= 0
    assert 0.0 < generator.person_height <= 1.0


@pytest.mark.parametrize("mode", ["compose", "composite", "twopass"])
@pytest.mark.parametrize("preset_id", ["CHORYE_MALE", "CHORYE_FEMALE"])
def test_generated_face_is_preserved(monkeypatch, mode, preset_id):
    """이전 얼굴 교체 설정이 남아 있어도 생성 결과를 그대로 전달한다."""
    from src.inference import pipeline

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

    output = build_generator(use_stub=False).generate(
        Image.new("RGB", (32, 48)), get_preset(preset_id))
    assert output.image is (generated if mode == "compose" else composed)


def test_diffusion_batch_groups_same_shape_and_falls_back(monkeypatch):
    """같은 해상도 묶음은 compose_scene_batch 한 번으로, 묶이지 않는 건은 한 건씩 생성한다.
    배치가 실패하면(메모리 부족 등) 그 묶음을 한 건씩 다시 만든다."""
    from src.inference import pipeline
    from src.inference.generator import GenerationInput

    monkeypatch.setenv("JOSEON_MODE", "compose")
    calls = {"batch": [], "single": 0}
    single = Image.new("RGB", (32, 48), (1, 2, 3))

    def compose_scene(**kwargs):
        calls["single"] += 1
        return single

    def compose_scene_batch(items, **kwargs):
        calls["batch"].append(len(items))
        return [Image.new("RGB", (32, 48), (index, 0, 0)) for index in range(len(items))]

    # 얼굴 사진 크기로 묶음을 가른다(실제 키는 모델 내부 해상도).
    monkeypatch.setattr(pipeline, "batch_key", lambda images, w, h: images[1].size)
    monkeypatch.setattr(pipeline, "compose_scene", compose_scene)
    monkeypatch.setattr(pipeline, "compose_scene_batch", compose_scene_batch)
    monkeypatch.setattr(pipeline, "release_gpu_cache", lambda: None)

    preset = get_preset("CHORYE_MALE")
    tall, wide = Image.new("RGB", (30, 40)), Image.new("RGB", (40, 30))
    inputs = [GenerationInput(tall, preset), GenerationInput(wide, preset),
              GenerationInput(tall, get_preset("HWANGAP_MALE"))]
    generator = build_generator(use_stub=False)

    outputs = generator.generate_batch(inputs)
    assert calls == {"batch": [2], "single": 1}
    assert [o.meta["batch"] for o in outputs] == ["2", "1", "2"]
    assert outputs[1].image is single
    assert outputs[2].meta["costume_id"] == "HWANGAP_MALE"      # 순서가 보존된다

    def failing_batch(items, **kwargs):
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(pipeline, "compose_scene_batch", failing_batch)
    calls["single"] = 0
    outputs = generator.generate_batch(inputs)
    assert calls["single"] == 3 and all(o.image is single for o in outputs)


def test_non_photo_style_is_composed_as_photo_then_restyled(monkeypatch):
    """실사가 아닌 화풍은 실사 프롬프트로 먼저 그리고, 그 한 장의 화풍만 바꾼다(2026-11-25).
    실사는 한 번만 그린다. JOSEON_RESTYLE=0이면 예전처럼 화풍 문단을 본문에 끼워 한 번에 그린다."""
    from src.inference import pipeline
    from src.inference.generator import GenerationInput
    from src.inference.preset_registry import STYLES

    monkeypatch.setenv("JOSEON_MODE", "compose")
    composed, restyled, calls = Image.new("RGB", (32, 48), (1, 1, 1)), Image.new("RGB", (32, 48), (2, 2, 2)), []

    def compose_scene(*, prompt, **kwargs):
        calls.append(("compose", prompt))
        return composed

    def restyle(image, prompt, **kwargs):
        calls.append(("restyle", prompt))
        assert image is composed
        return restyled

    def no_batch(items, **kwargs):
        raise AssertionError("화풍을 바꾸는 건은 묶지 않는다")

    monkeypatch.setattr(pipeline, "compose_scene", compose_scene)
    monkeypatch.setattr(pipeline, "restyle", restyle)
    monkeypatch.setattr(pipeline, "compose_scene_batch", no_batch)
    face = Image.new("RGB", (30, 40))
    photo = resolve("CHORYE", "CHORYE_MALE", "REALISTIC")
    ink = resolve("CHORYE", "CHORYE_MALE", "ORIENTAL_PAINTING")
    generator = build_generator(use_stub=False)

    output = generator.generate(face, ink)
    assert output.image is restyled and output.meta["restyle"] == "True"
    assert output.meta["style_id"] == "ORIENTAL_PAINTING"
    assert [kind for kind, _ in calls] == ["compose", "restyle"]
    assert calls[0][1] == photo.prompt                               # 1단계는 실사 프롬프트 그대로
    assert calls[1][1].startswith(STYLES["ORIENTAL_PAINTING"].clause)
    assert "change only the rendering style" in calls[1][1]
    assert "glasses" not in calls[1][1]            # 물건 이름을 적으면 없는 사람에게도 그려진다

    calls.clear()
    output = generator.generate(face, photo)
    assert output.image is composed and output.meta["restyle"] == "False"
    assert [kind for kind, _ in calls] == ["compose"]

    # 배치로 들어와도 화풍을 바꾸는 건은 한 건씩 두 번에 나눠 만든다.
    calls.clear()
    outputs = generator.generate_batch([GenerationInput(face, ink), GenerationInput(face, ink)])
    assert [o.image for o in outputs] == [restyled, restyled]
    assert [kind for kind, _ in calls] == ["compose", "restyle", "compose", "restyle"]

    monkeypatch.setenv("JOSEON_RESTYLE", "0")
    calls.clear()
    output = build_generator(use_stub=False).generate(face, ink)
    assert output.image is composed and calls == [("compose", ink.prompt)]


def test_diffusion_cancel_is_not_reported_as_failure(monkeypatch):
    """생성 중단(GenerationCancelled)은 GenerationError로 바뀌지 않고 그대로 올라간다."""
    from src.inference import pipeline
    from src.inference.generator import GenerationCancelled

    monkeypatch.setenv("JOSEON_MODE", "compose")

    def compose_scene(*, should_stop, **kwargs):
        assert should_stop()
        raise GenerationCancelled

    monkeypatch.setattr(pipeline, "compose_scene", compose_scene)
    with pytest.raises(GenerationCancelled):
        build_generator(use_stub=False).generate(
            Image.new("RGB", (32, 48)), get_preset("CHORYE_MALE"), should_stop=lambda: True)


def test_unknown_mode_fails_at_startup(monkeypatch):
    monkeypatch.setenv("JOSEON_MODE", "twopas")
    with pytest.raises(ValueError):
        build_generator(use_stub=False)


def test_twopass_prompt_matches_background():
    preset = get_preset("CHORYE_FEMALE")
    assert preset.scene_prompt.startswith(
        "Use image 1 as the scene. The person from image 2 standing at the wedding table")
    assert "image 3" not in preset.scene_prompt    # 2단계 입력은 [배경, 인물] 두 장


# ------------------------------------------------------------------ 얼굴 크롭

def test_face_crop_keeps_three_four_ratio_and_contains_face():
    """입력 사진을 얼굴 중심 3:4로 자른다.

    옷이 크게 찍힌 사진을 그대로 넣으면 모델이 그 옷을 베끼고 의상 프리셋을
    무시한다(outputs/review/51_API_john_남.png). 그래서 생성 직전에 자른다.
    """
    from src.inference.pipeline import face_crop

    image = Image.new("RGB", (512, 512))
    box = (163, 105, 155, 155)
    crop = face_crop(image, box)

    assert abs(crop.width / crop.height - 0.75) < 0.02
    # 잘라낸 영역이 원본보다 작아야 의미가 있다.
    assert crop.height < image.height


def test_face_crop_clamps_to_image_bounds():
    """얼굴이 가장자리에 있어도 이미지 밖을 자르지 않는다."""
    from src.inference.pipeline import face_crop

    image = Image.new("RGB", (400, 600))
    for box in ((0, 0, 120, 120), (280, 480, 120, 120)):
        crop = face_crop(image, box)
        assert crop.width > 0 and crop.height > 0
        assert crop.width <= image.width and crop.height <= image.height


def test_stub_generator_accepts_face_box():
    """worker가 face_box를 함께 넘기므로 모든 generator가 받아야 한다."""
    preset = get_preset("CHORYE_MALE")
    output = StubGenerator().generate(
        Image.new("RGB", (200, 260), (220, 180, 160)), preset, (10, 10, 60, 60))
    assert output.meta["costume_id"] == "CHORYE_MALE"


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

    from src.config.settings import InputQualityConfig
    from src.inference import input_quality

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
            background_id="CHORYE", costume_id="CHORYE_MALE",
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
            background_id="CHORYE", costume_id="CHORYE_MALE",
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
    from src.inference.schemas import GenerationRequest
    from src.inference.preset_registry import DEFAULT_STYLE_ID

    assert list_styles() == ["REALISTIC", "ORIENTAL_PAINTING", "ANIMATION"]
    assert DEFAULT_STYLE_ID == "REALISTIC"
    # 명세 v0.4: 세 ID는 모두 필수. API 스키마에 숨은 기본값이 없어야 한다.
    for name in ("background_id", "costume_id", "style_id"):
        assert GenerationRequest.model_fields[name].is_required(), name
    assert get_preset("CHORYE_MALE").style_id == DEFAULT_STYLE_ID


def test_unknown_style_rejected():
    from src.inference.preset_registry import UnknownStyleError

    with pytest.raises(UnknownStyleError):
        get_preset("CHORYE_MALE", style_id="OIL_PAINTING")


def test_all_three_styles_open_and_pending_gate_works(monkeypatch):
    """2026-11-03 결정: 세 화풍 모두 API에서 받는다. 막는 장치(PENDING_STYLE_IDS)는 살아 있어야 한다."""
    from src.inference import preset_registry as pr

    assert pr.PENDING_STYLE_IDS == frozenset()
    assert pr.list_registered_styles() == ["REALISTIC", "ORIENTAL_PAINTING", "ANIMATION"]
    for style in pr.list_styles():
        assert resolve("CHORYE", "CHORYE_MALE", style).style_id == style
    # 다시 막으면 API 경로는 404, allow_pending·get_preset은 통과
    monkeypatch.setattr(pr, "PENDING_STYLE_IDS", frozenset({"ANIMATION"}))
    assert pr.list_registered_styles() == ["REALISTIC", "ORIENTAL_PAINTING"]
    with pytest.raises(pr.UnknownStyleError):
        resolve("CHORYE", "CHORYE_MALE", "ANIMATION")
    assert resolve("CHORYE", "CHORYE_MALE", "ANIMATION", allow_pending=True).style_id == "ANIMATION"
    assert get_preset("CHORYE_MALE", style_id="ANIMATION").style_id == "ANIMATION"


@pytest.mark.parametrize("preset_id",
                         ["DOL_MALE", "CHORYE_FEMALE", "HWANGAP_MALE"])
def test_style_clause_sits_before_face_sentence(preset_id):
    """화풍 문단은 얼굴 고정 문장 앞에 들어가고, 얼굴 문장은 여전히 뒤쪽이다.
    초례 남·환갑 남만 얼굴 문장 뒤에 머리쓰개 문장 하나가 더 온다."""
    from src.inference.preset_registry import STYLES

    photo = get_preset(preset_id, style_id="REALISTIC")
    ink = get_preset(preset_id, style_id="ORIENTAL_PAINTING")
    for preset in (photo, ink):
        clause = STYLES[preset.style_id].clause
        for text in (preset.prompt, preset.scene_prompt):
            assert text.count(clause) == 1
            assert text.index(clause) < text.index("the person in image 2")
        tail = " Their headwear is the headwear from image 3, in the same shape it has there."
        assert preset.prompt.rstrip().removesuffix(tail).endswith("instantly.")
    assert "This is a photograph of" in photo.prompt
    assert "This is a picture of" in ink.prompt and "a photograph of" not in ink.prompt
    # 화풍은 본문 프롬프트 ID를 바꾸지 않고, 1단계(의상) 프롬프트는 화풍을 타지 않는다.
    assert ink.prompt_id == photo.prompt_id
    assert ink.costume_prompt == photo.costume_prompt
