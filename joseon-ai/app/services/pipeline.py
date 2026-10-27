"""실제 합성 파이프라인.

기본 경로는 [배경, 얼굴, 의상]을 모델에 함께 넣어 장면 전체를 생성한다.
생성된 얼굴은 후처리로 덧씌우지 않고 그대로 사용한다.

대안 경로는 의상을 입은 인물을 생성한 뒤 배경 프리셋에 코드로 합성한다.
배경 합성은 상위 폴더의 composite.py에서 저수준 헬퍼를 가져오며,
원본·결과를 디스크에 저장하지 않고 메모리에서 처리한다(가이드 §8-5).
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import numpy as np
from PIL import Image

# composite 경로는 상위 폴더 composite.py의 저수준 헬퍼를 재사용한다. 알고리즘을
# 복제하면 양쪽이 갈라지므로 조립(파일 입출력 없이)만 여기서 한다.
SYNTHETIC_DIR = Path(os.environ.get(
    "JOSEON_SYNTHETIC_DIR",
    Path(__file__).resolve().parents[3]))
if str(SYNTHETIC_DIR) not in sys.path:
    sys.path.insert(0, str(SYNTHETIC_DIR))

# Qwen-Image-Edit-2509 (Apache 2.0). klein은 FLUX Non-Commercial License라
# 운영 환경에서 쓸 수 없어 교체했다. 트랜스포머만 GGUF 양자화본을 쓰고 나머지
# 구성요소는 공식 저장소에서 받는다(_load_qwen).
#
# Lightning LoRA(Apache 2.0)로 40스텝 → 4스텝. CFG까지 끄면 688초 → 59초다.
# 품질 손실은 얼굴 정체성 쪽에 몰리는데, 그 부분은 프롬프트로 보완한다.
MODEL_ID = os.environ.get("JOSEON_MODEL_ID", "Qwen/Qwen-Image-Edit-2509")
# GGUF 양자화본 출처. 다른 모델(예: FireRed-Image-Edit-1.1, 같은 구조)을 양자화본으로 돌릴 때는
# JOSEON_GGUF_REPO / JOSEON_GGUF_FILE 로 바꾼다. {quant} 자리에 JOSEON_QUANT 값이 들어간다.
GGUF_REPO = os.environ.get("JOSEON_GGUF_REPO", "unsloth/Qwen-Image-Edit-2509-GGUF")
GGUF_FILE_TEMPLATE = os.environ.get("JOSEON_GGUF_FILE", "qwen-image-edit-2509-{quant}.gguf")
# 트랜스포머 bf16은 약 40GB라 24GB GPU에 들어가지 않는다. Q6_K(16.8GB)가 24GB에서
# 텍스트 인코더 오프로드와 함께 돌릴 수 있는 가장 높은 품질이다.
# JOSEON_QUANT=bf16 이면 양자화 없는 원본 트랜스포머(Qwen/Qwen-Image-Edit-2509
# transformer/, 40.9GB)를 쓴다. 48GB GPU(L40S) 전용이다. JOSEON_TRANSFORMER_FILE 에
# ComfyUI 형식 단일 safetensors 경로를 주면 다시 내려받지 않고 그 파일을 읽는다.
DEFAULT_QUANT = "Q6_K"
UNQUANTIZED = {"bf16", "none", "full"}
# Lightning LoRA 출처. 모델을 바꾸면(예: 2511) 그 모델용 LoRA로 함께 바꿔야 한다.
# JOSEON_LIGHTNING_REPO / JOSEON_LIGHTNING_FILE 로 덮어쓴다. {steps} 자리에 스텝 수가 들어간다.
LIGHTNING_REPO = os.environ.get("JOSEON_LIGHTNING_REPO", "lightx2v/Qwen-Image-Lightning")
LIGHTNING_FILE = os.environ.get(
    "JOSEON_LIGHTNING_FILE",
    "Qwen-Image-Edit-2509/Qwen-Image-Edit-2509-Lightning-{steps}steps-V1.0-bf16.safetensors")

# 1단계 생성 해상도. 상위 폴더 실험에서 고정한 값이다. 명시하지 않으면 파이프라인이
# 입력 얼굴 사진 해상도를 따라가 저해상도로 생성된다.
STAGE1_WIDTH = 896
STAGE1_HEIGHT = 1152


def _load_transformer(quant: str):
    """트랜스포머 가중치만 고른다. GGUF 등급이면 양자화본, bf16이면 원본."""
    import torch
    from diffusers import GGUFQuantizationConfig, QwenImageTransformer2DModel
    from huggingface_hub import hf_hub_download

    if quant.strip().lower() in UNQUANTIZED:
        local_file = os.environ.get("JOSEON_TRANSFORMER_FILE", "").strip()
        if local_file:
            # ComfyUI 배포본(qwen_image_edit_2509_bf16.safetensors)과 같은 단일 파일.
            # GGUF와 같은 변환 경로를 타므로 키 이름이 그대로 맞는다.
            return QwenImageTransformer2DModel.from_single_file(
                local_file, torch_dtype=torch.bfloat16,
                config=MODEL_ID, subfolder="transformer")
        return QwenImageTransformer2DModel.from_pretrained(
            MODEL_ID, subfolder="transformer", torch_dtype=torch.bfloat16)

    gguf_path = hf_hub_download(repo_id=GGUF_REPO,
                                filename=GGUF_FILE_TEMPLATE.format(quant=quant))
    # 저장은 양자화된 상태로 두고 계산할 때만 bf16으로 푼다.
    return QwenImageTransformer2DModel.from_single_file(
        gguf_path,
        quantization_config=GGUFQuantizationConfig(compute_dtype=torch.bfloat16),
        torch_dtype=torch.bfloat16,
        config=MODEL_ID,
        subfolder="transformer",
    )


def _load_qwen(quant: str):
    """트랜스포머만 따로 고르고, 나머지 컴포넌트는 원본 저장소에서 받아 조립한다.

    상위 폴더 synthesize_qwen.load_pipeline과 같은 구성이다. 그 파일은 실험
    스크립트라 저장소에 포함되지 않으므로 여기에 옮겨 둔다.
    """
    import torch
    from diffusers import QwenImageEditPlusPipeline

    transformer = _load_transformer(quant)
    pipeline = QwenImageEditPlusPipeline.from_pretrained(
        MODEL_ID, transformer=transformer, torch_dtype=torch.bfloat16)
    # 24GB GPU 1장에 올리기 위한 모듈 단위 오프로드.
    pipeline.enable_model_cpu_offload()
    return pipeline


class _Lazy:
    """모델을 첫 호출에서 한 번만 적재한다. 적재는 수십 초가 걸린다."""

    def __init__(self) -> None:
        self._pipeline = None
        self._steps = None
        self._lock = threading.Lock()

    def get(self, steps: int):
        # Lightning LoRA는 스텝 수별로 파일이 다르다. 스텝이 바뀌면 다시 올린다.
        if self._pipeline is None or self._steps != steps:
            with self._lock:
                if self._pipeline is None or self._steps != steps:
                    from huggingface_hub import hf_hub_download

                    pipeline = _load_qwen(
                        os.environ.get("JOSEON_QUANT", DEFAULT_QUANT))
                    if steps in (4, 8):
                        pipeline.load_lora_weights(hf_hub_download(
                            LIGHTNING_REPO, LIGHTNING_FILE.format(steps=steps)))
                    self._pipeline = pipeline
                    self._steps = steps
        return self._pipeline


_lazy_pipeline = _Lazy()


# --------------------------------------------------------- 입력 얼굴 전처리

# 입력 사진을 얼굴 중심으로 자를지. 끄면 받은 사진을 그대로 모델에 넣는다.
FACE_CROP = os.environ.get("JOSEON_FACE_CROP", "1").strip().lower() \
    in {"1", "true", "yes", "on"}


def face_crop(image: Image.Image, box: tuple[int, int, int, int], *,
              scale: float | None = None, up: float = 0.45,
              ratio: float = 0.75) -> Image.Image:
    """입력 사진을 얼굴 중심 3:4로 자른다.

    왜 필요한가: 입력 사진에 옷이 크게 찍혀 있으면 모델이 image 2를 "사람 + 그 옷"
    으로 보고 의상 프리셋(image 3)을 통째로 무시한다. 정장 차림 증명사진을 넣었더니
    한복이 전혀 입혀지지 않고 정장 그대로 배경에만 합성된 결과가 나왔다
    (outputs/review/51_API_john_남.png). 같은 사진을 얼굴만 남기고 자르자 한복이
    정확히 적용됐다(53_john_크롭_생성.png).

    베낄 옷이 프레임에 없으면 모델은 image 3에서 가져올 수밖에 없다. 이쪽이
    프롬프트로 "의상을 지켜라"라고 더 세게 쓰는 것보다 확실하다.

    얼굴 박스는 입력 품질 검사에서 이미 구해 둔 값을 받으므로 검출을 다시 하지
    않는다. scale은 얼굴 높이의 몇 배를 담을지, up은 그 중 얼굴 중심 위쪽 비율이다
    (0.45면 머리 위 여백을 조금 더 준다).

    주의: 여기서 자른 크기가 그대로 출력 해상도가 되지는 않는다. 출력 크기는
    compose_scene이 배경 비율과 JOSEON_OUTPUT_HEIGHT로 따로 정한다.
    """
    if scale is None:
        scale = float(os.environ.get("JOSEON_FACE_CROP_SCALE", 2.2))

    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2

    crop_h = min(h * scale, image.height)
    crop_w = min(crop_h * ratio, image.width)
    # 가로가 먼저 걸리면 세로를 맞춰 비율을 유지한다.
    crop_h = min(crop_h, crop_w / ratio)

    left = min(max(0.0, cx - crop_w / 2), image.width - crop_w)
    top = min(max(0.0, cy - crop_h * up), image.height - crop_h)
    return image.crop((int(left), int(top),
                       int(left + crop_w), int(top + crop_h)))


# ----------------------------------------------- Stage 0: 입력 사진의 액세서리 제거

# 입력 사진의 모자·선글라스·이어폰을 편집 모델로 먼저 지울지. 기본 켬.
STAGE0 = os.environ.get("JOSEON_STAGE0", "1").strip().lower() in {"1", "true", "yes", "on"}
# 운영에서는 사진에 무엇이 있는지 모르므로 한 문장으로 전부 다룬다. 단일 이미지 편집
# 지시에서는 지울 물건의 이름을 부르는 것이 정상 용법이다(compose 프롬프트의 "원하지
# 않는 것은 이름을 부르지 않는다"는 세 장을 합성할 때의 규칙이다). "그 외는 그대로"를
# 길게 적어 얼굴·옷·배경이 바뀌지 않게 잡는다.
STAGE0_PROMPT = (
    "Remove any hat, cap, headband, sunglasses and earphones this person is wearing, "
    "and show their natural hair and bare ears instead. Everything else stays exactly "
    "as it is: the same face with the same features and expression, the same skin, "
    "the same clothes, the same pose, the same lighting and the same background."
)
# 편집 해상도. 입력 비율을 유지하며 이 면적에 맞춘다(3:4 크롭이면 896×1152).
STAGE0_AREA = 896 * 1152


def _fit_area(size: tuple[int, int], area: int) -> tuple[int, int]:
    w, h = size
    scale = (area / (w * h)) ** 0.5
    return _round16(int(w * scale)), _round16(int(h * scale))


def remove_accessories(face: Image.Image, *, steps: int, seed: int) -> Image.Image:
    """입력 사진에서 모자·선글라스·이어폰을 지운 자연스러운 사진을 만든다.

    왜 이렇게 하는가: 입력 사진에 있는 것은 결과에 그대로 복사된다(이어폰 → 결과 귀의
    이어폰, 캡 → 가체 아래 캡). 프롬프트로는 못 지웠고(4변형 전부 실패), 입력에서
    해당 영역을 덮거나 잘라내면 모자와 함께 정체성·구도까지 빠졌다(얼굴 타원 마스크는
    won의 얼굴을 다른 사람으로 만들었다). 편집 모델로 "모자 없는 사진"을 만들어 주면
    사진의 맥락이 그대로라 부작용 없이 물건만 사라진다
    (outputs/prompt_faceonly, outputs/prompt_stage0 README).

    같은 모델·같은 Lightning LoRA를 쓰므로 steps는 생성과 같은 값을 넘겨야 모델을 다시
    올리지 않는다. 3090 Ti에서 약 33초.
    """
    width, height = _fit_area(face.size, STAGE0_AREA)
    return _edit([face], STAGE0_PROMPT, steps=steps, guidance=1.0, seed=seed,
                 width=width, height=height)


# --------------------------------------------------------- 기본 경로: 한 번에 생성

def _round16(value: int) -> int:
    """모델이 받아들이는 16의 배수로 내린다. 그냥 넘기면 모델이 알아서 내리는데,
    출력 크기를 미리 알 수 없어 혼란스러우므로 여기서 맞춘다."""
    return max(16, (value // 16) * 16)


def compose_scene(face: Image.Image, costume: Image.Image,
                  background: Image.Image, prompt: str,
                  steps: int, guidance: float, seed: int) -> Image.Image:
    """얼굴·의상·배경 세 장을 한 번에 넣어 장면 전체를 생성한다.

    처음에는 이 방식을 피하고 배경을 코드로 합성했다. 모델이 배경을 재구성해
    발밑에 회색 판이 생기거나 색이 바래는 문제가 있었기 때문이다. 그런데 실제로
    비교해 보니 배경 프리셋(벚꽃·단청·석등·돌바닥)이 그대로 유지됐고, 오히려
    코드 합성 쪽이 "오려붙인 티"가 훨씬 심했다.

    차이는 조명이다. 코드 합성은 정면 균일광으로 뽑은 인물을 측광 배경에 얹으므로
    명암 방향이 어긋나고 발밑 그림자도 코드가 그린 타원이라 어색하다. 한 번에
    생성하면 인물과 배경이 같은 광원 아래 그려지고 모델이 진짜 캐스트 그림자를
    만든다.

    대가로 인물이 작아진다. 프롬프트로 키울 수 있지만, 자연스러움이 우선이라면
    감수할 만하다는 판단이다.
    """
    width, height = _scene_size(background)
    # 입력 순서 [배경, 얼굴, 의상]은 프롬프트의 image 1/2/3 번호와 일치해야 한다.
    return _edit([background, face, costume], prompt, steps=steps,
                 guidance=guidance, seed=seed, width=width, height=height)


def _scene_size(background: Image.Image) -> tuple[int, int]:
    # 출력 크기는 배경 프리셋의 "비율"만 따르고 크기는 설정값을 쓴다. 프리셋 이미지를
    # 클로즈업으로 잘라 쓰면 원본이 작아지는데, 그 크기를 그대로 따라가면 출력이
    # 저해상도가 되어 출력 품질 검사에 걸린다. 실측상 생성 시간은 해상도에 거의
    # 비례하지 않으므로(0.55MP 51초 vs 2.41MP 65초) 크게 잡아도 손해가 없다.
    target_h = int(os.environ.get("JOSEON_OUTPUT_HEIGHT", 1440))
    return (_round16(int(target_h * background.width / background.height)),
            _round16(target_h))


def _edit(images: list[Image.Image], prompt: str, *, steps: int, guidance: float,
          seed: int, width: int, height: int) -> Image.Image:
    import torch

    pipeline = _lazy_pipeline.get(steps)
    kwargs = dict(
        image=[image.convert("RGB") for image in images],
        prompt=prompt,
        num_inference_steps=steps,
        true_cfg_scale=guidance,
        height=height,
        width=width,
        generator=torch.Generator(device="cpu").manual_seed(seed),
    )
    # true_cfg_scale > 1이면 스텝마다 forward가 2회라 2배 느려진다. 1.0이면 CFG가
    # 꺼지고 negative_prompt도 무력화되므로 전달하지 않는다.
    if guidance > 1.0:
        kwargs["negative_prompt"] = ""

    output = pipeline(**kwargs)
    return output.images[0]


# ------------------------------------------- 대안 경로: 의상만 먼저 생성 후 배경 합성

def wear_costume(face: Image.Image, costume: Image.Image, prompt: str,
                 steps: int, guidance: float, seed: int) -> Image.Image:
    """배경 없이 의상만 입힌다. composite·twopass 경로의 1단계다.

    입력 순서 [얼굴, 의상]은 실험으로 정했다. 의상을 뒤에 둬서 프리셋 충실도를
    높인다.
    """
    return _edit([face, costume], prompt, steps=steps, guidance=guidance,
                 seed=seed, width=STAGE1_WIDTH, height=STAGE1_HEIGHT)


def place_in_scene(person: Image.Image, background: Image.Image, prompt: str,
                   steps: int, guidance: float, seed: int) -> Image.Image:
    """1단계 인물을 모델로 배경에 넣는다. twopass 경로의 2단계다.

    코드 합성(place_on_background)은 배경을 픽셀 그대로 지키지만 조명이 어긋나
    오려 붙인 티가 난다. 여기서는 모델이 인물을 장면 조명 아래 다시 그린다.
    얼굴과 의상이 이미 한 장에 정해져 있어서, compose처럼 세 장을 한꺼번에 주는
    것보다 모델이 신경 쓸 것이 적다.
    """
    width, height = _scene_size(background)
    # 입력 순서 [배경, 인물]은 프롬프트의 image 1/2 번호와 일치해야 한다.
    return _edit([background, person], prompt, steps=steps, guidance=guidance,
                 seed=seed, width=width, height=height)


def place_on_background(person: Image.Image, place: Image.Image, *,
                        person_height: float, ground_y: float, center_x: float,
                        match: float, shadow_angle: float,
                        shadow: bool = True) -> Image.Image:
    """인물의 배경을 제거해 배경 프리셋 위에 얹는다.

    composite.py와 동일하되 파일을 거치지 않는다. 배경을 모델이 다시 그리지 않으므로
    배경 프리셋의 색·디테일이 픽셀 그대로 유지된다.
    """
    import composite as cp

    cut = cp._trim(cp._remove_background(person.convert("RGB")))
    cut = cp._match_color(cut, place.convert("RGB"), match)

    canvas = place.convert("RGB").copy()
    pw, ph = canvas.size

    target_h = max(1, int(ph * person_height))
    target_w = max(1, int(cut.size[0] * target_h / cut.size[1]))
    cut = cut.resize((target_w, target_h), Image.LANCZOS)

    feet_y = int(ph * ground_y)
    foot_x = int(pw * center_x)

    if shadow:
        sw = max(8, int(target_w * 0.55))
        sh = max(6, int(target_h * 0.035))
        blur = max(3.0, sh * 0.5)
        rad = np.radians(shadow_angle)
        off_x = int(np.cos(rad) * target_w * 0.22)
        off_y = int(abs(np.sin(rad)) * sh * 0.5)

        cast = cp._ground_shadow((int(sw * 1.5), sh), blur=blur * 1.6, opacity=55)
        canvas.paste(cast, (foot_x + off_x - cast.size[0] // 2,
                            feet_y + off_y - cast.size[1] // 2), cast)
        contact = cp._ground_shadow((sw, sh), blur=blur, opacity=95)
        canvas.paste(contact, (foot_x - contact.size[0] // 2,
                               feet_y - contact.size[1] // 2), contact)

    canvas.paste(cut, (foot_x - target_w // 2, feet_y - target_h), cut)
    return canvas
