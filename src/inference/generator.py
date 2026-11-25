"""이미지 합성 추론 wrapper.

가이드 §3: "어떤 모델이 3장 이미지와 프롬프트를 한 번에 안정적으로 처리하는지는
PoC로 검증해야 한다." 그래서 모델을 직접 부르지 않고 Generator 프로토콜 뒤에 두어
교체 가능하게 만든다. 현재는 pipeline.py의 Qwen-Image-Edit-2509 경로를 쓴다.

StubGenerator는 GPU 없이 API·큐·취소·품질검사를 테스트하기 위한 더미다. 실제
추론을 돌리지 않고 배경 위에 의상을 합성한 이미지를 즉석에서 만든다.

주의: 모델 로딩은 수십 초가 걸리고 VRAM을 점유하므로 FastAPI 이벤트 루프에서
직접 실행하지 않는다(§5). GPU worker 스레드에서만 호출한다.
"""
from __future__ import annotations

import io
import os
import time
from dataclasses import dataclass
from typing import Protocol

from PIL import Image

from .pipeline import GenerationCancelled, ShouldStop
from .preset_registry import Preset


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


class GenerationError(RuntimeError):
    """모델 실행 실패. 호출부에서 GENERATION_FAILED로 매핑한다."""


@dataclass(frozen=True)
class GenerationOutput:
    image: Image.Image
    # 어떤 모델·프리셋 버전으로 만들었는지 기록용(§8-6). 이미지 내용은 담지 않는다.
    meta: dict[str, str]


@dataclass(frozen=True)
class GenerationInput:
    """생성 요청 한 건. 배치로 묶을 때의 단위다."""

    face: Image.Image
    preset: Preset
    face_box: tuple[int, int, int, int] | None = None


class Generator(Protocol):
    def warm_up(self) -> None:
        """모델을 미리 적재한다. 기동 직후 GpuWorker가 한 번 부른다(§5 준비 상태)."""
        ...

    def generate(self, face: Image.Image, preset: Preset,
                 face_box: tuple[int, int, int, int] | None = None,
                 should_stop: ShouldStop | None = None) -> GenerationOutput:
        """한 건 생성. should_stop()이 참이 되면 GenerationCancelled로 중단한다."""
        ...

    def generate_batch(self, inputs: list[GenerationInput],
                       should_stop: ShouldStop | None = None
                       ) -> list[GenerationOutput | GenerationError]:
        """여러 건을 묶어 생성한다. 결과는 inputs와 같은 순서이며, 실패한 건은 그 자리에
        GenerationError를 담아 돌려준다(다른 건은 계속 처리). 전체 중단은 GenerationCancelled."""
        ...


class StubGenerator:
    """GPU 없이 동작하는 더미 생성기.

    배경 위에 의상 프리셋을 얹고 그 위에 입력 얼굴을 작게 올린다. 결과가 예쁘지는
    않지만 얼굴이 검출되고 해상도가 맞으므로 출력 품질 검사까지 통과한다. API
    계약·큐·취소 테스트를 GPU 없이 돌리기 위한 것이다.
    """

    def __init__(self, delay_sec: float = 0.0) -> None:
        self.delay_sec = delay_sec

    def warm_up(self) -> None:
        return None   # 적재할 모델이 없다

    def generate(self, face: Image.Image, preset: Preset,
                 face_box: tuple[int, int, int, int] | None = None,
                 should_stop: ShouldStop | None = None) -> GenerationOutput:
        # face_box는 쓰지 않는다. 실제 generator와 호출 형태만 맞춘다.
        # 지연은 짧게 끊어 자면서 취소를 확인한다(실제 generator의 스텝 사이 확인에 해당).
        deadline = time.monotonic() + self.delay_sec
        while True:
            if should_stop is not None and should_stop():
                raise GenerationCancelled
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.05, remaining))
        try:
            background = Image.open(preset.background_path).convert("RGB")
            costume = Image.open(preset.costume_path).convert("RGB")
        except OSError as exc:
            raise GenerationError(f"프리셋 자산을 열 수 없습니다: {exc}") from exc

        canvas = background.copy()
        bw, bh = canvas.size

        # 의상을 배경 중앙에 반투명으로 얹는다.
        ch = int(bh * 0.9)
        cw = max(1, int(costume.size[0] * ch / costume.size[1]))
        canvas.paste(costume.resize((cw, ch), Image.LANCZOS),
                     ((bw - cw) // 2, bh - ch))

        # 얼굴을 의상 머리 위치쯤에 올린다.
        fh = max(1, int(bh * 0.12))
        fw = max(1, int(face.size[0] * fh / face.size[1]))
        canvas.paste(face.resize((fw, fh), Image.LANCZOS),
                     ((bw - fw) // 2, int(bh * 0.08)))

        return GenerationOutput(
            image=canvas,
            meta={"generator": "stub", "background_id": preset.background_id.value,
                  "costume_id": preset.costume_id.value, "prompt_id": preset.prompt_id,
                  "style_id": preset.style_id},
        )

    def generate_batch(self, inputs: list[GenerationInput],
                       should_stop: ShouldStop | None = None
                       ) -> list[GenerationOutput | GenerationError]:
        return _one_by_one(self, inputs, should_stop)


def _one_by_one(generator: Generator, inputs: list[GenerationInput],
                should_stop: ShouldStop | None
                ) -> list[GenerationOutput | GenerationError]:
    """배치로 묶지 않고 한 건씩 생성한다. 한 건의 실패가 다른 건을 막지 않는다."""
    results: list[GenerationOutput | GenerationError] = []
    for item in inputs:
        try:
            results.append(generator.generate(item.face, item.preset, item.face_box, should_stop))
        except GenerationError as exc:
            results.append(exc)
    return results


class DiffusionGenerator:
    """실제 추론 generator.

    pipeline.py에서 장면을 생성하거나, 의상 생성 후 배경을 코드로 합성한다.
    모델 적재는 pipeline 쪽에서 첫 호출 때 한 번만 수행한다.

    파라미터 기본값은 상위 폴더 실험에서 확정한 값이다. 전부 환경변수로 덮어쓸 수
    있게 둔다(§3.1 "수치 기준을 하드코딩하지 말 것").
    """

    def __init__(self, steps: int | None = None, guidance: float | None = None,
                 seed: int | None = None) -> None:
        self.steps = steps if steps is not None else _env_int("JOSEON_STEPS", 4)
        # Qwen의 true_cfg_scale. 1.0이면 CFG가 꺼져 스텝당 forward가 1회로 줄어
        # 2배 빨라진다. Lightning LoRA는 CFG 없이 쓰도록 만들어진 것이라 1.0이 맞다.
        self.guidance = (guidance if guidance is not None
                         else _env_float("JOSEON_GUIDANCE", 1.0))
        # 시드 고정. 같은 입력이면 같은 결과가 나와 재현·디버깅이 가능하다.
        self.seed = seed if seed is not None else _env_int("JOSEON_SEED", 2024)

        # 배경 프리셋이 3:4 세로다. 상위 폴더에서 쓰던 0.78은 가로형 배경 기준이라
        # 세로 배경에서는 인물이 작아 보인다. 0.78/0.88/0.95를 비교해 0.88로 잡았다
        # (0.95는 머리가 처마에 닿는다).
        self.person_height = _env_float("JOSEON_PERSON_HEIGHT", 0.88)
        self.ground_y = _env_float("JOSEON_GROUND_Y", 0.97)
        self.center_x = _env_float("JOSEON_CENTER_X", 0.5)
        self.color_match = _env_float("JOSEON_COLOR_MATCH", 0.35)
        self.shadow_angle = _env_float("JOSEON_SHADOW_ANGLE", 120.0)

        # "compose": 세 장을 한 번에 넣어 장면 전체를 생성(기본).
        # "composite": 의상만 생성하고 배경은 코드로 합성.
        # "twopass": 의상만 생성하고 배경은 모델로 한 번 더 합성.
        # compose가 조명·그림자가 일관돼 훨씬 자연스럽다. composite은 배경을
        # 픽셀 단위로 보존해야 하거나 인물 크기를 정확히 통제해야 할 때 쓴다.
        self.mode = os.environ.get("JOSEON_MODE", "compose")
        # 실사가 아닌 화풍을 "실사로 그린 뒤 화풍만 바꾸기"로 만들지(기본 켬, compose 모드에서만).
        # 0이면 예전처럼 화풍 문단을 본문에 끼워 한 번에 그린다.
        self.restyle = os.environ.get("JOSEON_RESTYLE", "1").strip().lower() in {"1", "true", "yes", "on"}
        if self.mode not in {"compose", "composite", "twopass"}:
            # 오타로 엉뚱한 경로를 타지 않도록 기동 시점에 막는다.
            raise ValueError(f"알 수 없는 JOSEON_MODE: {self.mode}")

    def warm_up(self) -> None:
        """모델·LoRA를 지금 적재한다.

        예전에는 첫 생성 요청에서 적재했는데, 그러면 기동 후 첫 관람객의 작업에 적재 시간
        (캐시 있음 60~120초, 없으면 다운로드 수십 분)이 얹혀 300초 제한을 넘길 수 있었다.
        서비스 쪽 요청(2026-10-20)으로 기동 시 적재로 바꿨다. 적재가 끝나기 전에는 /health가
        준비 완료를 돌려주지 않는다(gpu_worker.GpuWorker.ready).
        """
        from . import pipeline

        pipeline._lazy_pipeline.get(self.steps)

    def _prepare(self, item: GenerationInput):
        """얼굴 크롭과 프리셋 자산 읽기. (얼굴, 의상, 배경, 크롭 여부)를 돌려준다."""
        from . import pipeline

        # 입력 사진에 옷이 크게 찍혀 있으면 모델이 그 옷을 베끼고 의상 프리셋을
        # 무시한다. 얼굴만 남기면 베낄 옷이 프레임에 없다. 자세한 근거는
        # pipeline.face_crop의 주석을 참고할 것.
        face, cropped = item.face, False
        if pipeline.FACE_CROP and item.face_box is not None:
            face = pipeline.face_crop(face, item.face_box)
            cropped = True
        try:
            costume = Image.open(item.preset.costume_path).convert("RGB")
            background = Image.open(item.preset.background_path).convert("RGB")
        except OSError as exc:
            raise GenerationError(f"프리셋 자산을 열 수 없습니다: {exc}") from exc
        return face, costume, background, cropped

    def _restyle_prompt(self, preset: Preset) -> str | None:
        """이 요청을 두 번에 나눠 만들 때의 2단계 프롬프트. 한 번에 만들면 None."""
        if self.restyle and self.mode == "compose":
            return preset.restyle_prompt
        return None

    def _output(self, image: Image.Image, preset: Preset, cropped: bool,
                batch: int) -> GenerationOutput:
        from . import pipeline

        return GenerationOutput(
            image=image,
            meta={"generator": "diffusion", "model": pipeline.MODEL_ID,
                  "background_id": preset.background_id.value,
                  "costume_id": preset.costume_id.value, "prompt_id": preset.prompt_id,
                  "style_id": preset.style_id,
                  "steps": str(self.steps), "seed": str(self.seed),
                  "mode": self.mode, "face_crop": str(cropped), "batch": str(batch),
                  "restyle": str(self._restyle_prompt(preset) is not None)},
        )

    def generate(self, face: Image.Image, preset: Preset,
                 face_box: tuple[int, int, int, int] | None = None,
                 should_stop: ShouldStop | None = None) -> GenerationOutput:
        from . import pipeline

        face, costume, background, cropped = self._prepare(
            GenerationInput(face, preset, face_box))

        try:
            if self.mode == "compose":
                # 기본 경로: 세 장을 한 번에 넣어 장면 전체를 생성한다.
                # 실사가 아닌 화풍은 실사로 먼저 그리고, 그 한 장의 화풍만 바꾼다.
                restyle_prompt = self._restyle_prompt(preset)
                final = pipeline.compose_scene(
                    face=face, costume=costume, background=background,
                    prompt=preset.photo_prompt if restyle_prompt else preset.prompt,
                    steps=self.steps,
                    guidance=self.guidance, seed=self.seed, should_stop=should_stop)
                if restyle_prompt:
                    final = pipeline.restyle(
                        final, restyle_prompt, steps=self.steps,
                        guidance=self.guidance, seed=self.seed, should_stop=should_stop)
            elif self.mode == "twopass":
                # 얼굴·의상을 먼저 확정한 뒤 모델이 배경 조명 아래 다시 그린다.
                # 모델 호출이 2회라 compose의 약 2배가 걸린다.
                person = pipeline.wear_costume(
                    face=face, costume=costume, prompt=preset.costume_prompt,
                    steps=self.steps, guidance=self.guidance, seed=self.seed,
                    should_stop=should_stop)
                final = pipeline.place_in_scene(
                    person=person, background=background,
                    prompt=preset.scene_prompt, steps=self.steps,
                    guidance=self.guidance, seed=self.seed, should_stop=should_stop)
            elif self.mode == "composite":
                # 대안 경로: 의상만 생성하고 배경은 코드로 합성한다. 배경을 픽셀
                # 단위로 보존해야 할 때 쓴다. 대신 조명이 배경과 어긋난다.
                person = pipeline.wear_costume(
                    face=face, costume=costume, prompt=preset.costume_prompt,
                    steps=self.steps, guidance=self.guidance, seed=self.seed,
                    should_stop=should_stop)
                final = pipeline.place_on_background(
                    person=person, place=background,
                    person_height=self.person_height, ground_y=self.ground_y,
                    center_x=self.center_x, match=self.color_match,
                    shadow_angle=self.shadow_angle)

        except (GenerationError, GenerationCancelled):
            raise
        except Exception as exc:
            # torch OOM, 모델 다운로드 실패 등. 사유만 남기고 이미지는 남기지 않는다.
            failure = f"{type(exc).__name__}: {exc}"
        else:
            failure = None

        if failure is not None:
            # 원래 예외를 이어 붙이지 않는다(from exc 금지). 예외의 traceback이 생성 중이던 GPU 텐서를
            # 붙잡고 있어서, 메모리 부족으로 한 번 실패하면 그 메모리가 풀리지 않아 이후 요청이 전부
            # 실패했다(2026-11-18, 상주 모드). except 블록을 벗어난 뒤 캐시를 비우고 사유만 올린다.
            pipeline.release_gpu_cache()
            raise GenerationError(failure)
        return self._output(final, preset, cropped, batch=1)

    def generate_batch(self, inputs: list[GenerationInput],
                       should_stop: ShouldStop | None = None
                       ) -> list[GenerationOutput | GenerationError]:
        """compose 모드에서 여러 건을 모델 한 번 호출로 생성한다.

        한 배치로 묶을 수 있는 것은 출력 크기와 입력 해상도가 같은 건들이다(pipeline.batch_key.
        운영에서는 배경·얼굴 크롭·의상이 모두 3:4라 전부 같은 묶음이 된다). 묶이지 않는 건,
        compose가 아닌 모드, CFG를 켠 경우(guidance > 1)는 한 건씩 처리한다. 배치 생성이
        메모리 부족 등으로 실패하면 그 묶음을 한 건씩 다시 시도한다.
        실사가 아닌 화풍(두 번에 나눠 만드는 건)은 묶지 않고 한 건씩 만든다.
        """
        from . import pipeline

        if len(inputs) <= 1 or self.mode != "compose" or self.guidance > 1.0:
            return _one_by_one(self, inputs, should_stop)

        results: list[GenerationOutput | GenerationError | None] = [None] * len(inputs)
        prepared: dict[int, tuple] = {}
        groups: dict[tuple, list[int]] = {}
        for index, item in enumerate(inputs):
            try:
                face, costume, background, cropped = self._prepare(item)
            except GenerationError as exc:
                results[index] = exc
                continue
            prepared[index] = (face, costume, background, cropped)
            if self._restyle_prompt(item.preset):
                groups[("restyle", index)] = [index]       # 혼자인 묶음 → 아래에서 generate()로 간다
                continue
            key = pipeline.batch_key([background, face, costume],
                                     *pipeline._scene_size(background))
            groups.setdefault(key, []).append(index)

        for indexes in groups.values():
            images = None
            if len(indexes) > 1:
                try:
                    images = pipeline.compose_scene_batch(
                        [(*prepared[i][:3], inputs[i].preset.prompt) for i in indexes],
                        steps=self.steps, seed=self.seed, should_stop=should_stop)
                except GenerationCancelled:
                    raise
                except Exception:
                    # 메모리 부족 등. 아래에서 한 건씩 다시 만든다.
                    pass
                if images is None:
                    # except 블록 밖에서 비운다. 블록 안에서는 예외가 아직 GPU 텐서를 붙잡고 있다.
                    pipeline.release_gpu_cache()
            if images is not None:
                for index, image in zip(indexes, images):
                    results[index] = self._output(image, inputs[index].preset,
                                                  prepared[index][3], batch=len(indexes))
            else:
                for index, result in zip(indexes, _one_by_one(
                        self, [inputs[i] for i in indexes], should_stop)):
                    results[index] = result
        return results


def build_generator(use_stub: bool) -> Generator:
    return StubGenerator() if use_stub else DiffusionGenerator()


def encode_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
