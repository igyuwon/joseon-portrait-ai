"""실제 합성 파이프라인.

기본 경로는 [배경, 얼굴, 의상]을 모델에 함께 넣어 장면 전체를 생성한다.
생성된 얼굴은 후처리로 덧씌우지 않고 그대로 사용한다.

대안 경로는 의상을 입은 인물을 생성한 뒤 배경 프리셋에 코드로 합성한다.
배경 합성은 src/utils/composite.py에서 저수준 헬퍼를 가져오며,
원본·결과를 디스크에 저장하지 않고 메모리에서 처리한다(가이드 §8-5).
"""
from __future__ import annotations

import os
import threading
from typing import Callable

import numpy as np
from PIL import Image


class GenerationCancelled(Exception):
    """취소·시간 초과로 생성을 중간에 멈췄다. 결과는 없다."""


# 생성 도중 "지금 멈춰야 하는가"를 묻는 함수. 스텝 사이마다 호출한다.
ShouldStop = Callable[[], bool]

# composite 경로는 src/utils/composite.py의 저수준 헬퍼를 재사용한다(place_on_background에서
# 가져온다). 알고리즘을 복제하면 양쪽이 갈라지므로 조립(파일 입출력 없이)만 여기서 한다.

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
# 모듈 단위 CPU 오프로드(기본 켬). 24GB GPU에서는 텍스트 인코더(16.6GB)와 트랜스포머(Q6_K 16.7GB)를
# 함께 올릴 수 없어 쓸 때만 GPU로 옮긴다. VRAM이 40GB 이상이면 JOSEON_CPU_OFFLOAD=0으로 꺼서
# 모델을 GPU에 계속 둔다(생성마다 옮기는 시간이 없어진다). 24GB에서 끄면 적재 중 메모리 부족이 난다.
CPU_OFFLOAD = os.environ.get("JOSEON_CPU_OFFLOAD", "1").strip().lower() \
    not in {"0", "false", "no", "off"}
# 상주 모드(JOSEON_CPU_OFFLOAD=0)의 장치 배치. 트랜스포머는 항상 cuda:0(CUDA_VISIBLE_DEVICES의 첫 장)에
# 둔다. 24GB GPU 한 장에는 전부 올라가지 않으므로 두 장을 쓸 때는 텍스트 인코더를 다른 장으로 보낸다.
#   CUDA_VISIBLE_DEVICES=2,1 JOSEON_CPU_OFFLOAD=0 JOSEON_TEXT_ENCODER_DEVICE=cuda:1
# VAE는 기본으로 트랜스포머와 같은 장에 둔다(JOSEON_VAE_DEVICE로 바꾼다).
MAIN_DEVICE = "cuda:0"
TEXT_ENCODER_DEVICE = os.environ.get("JOSEON_TEXT_ENCODER_DEVICE", "").strip() or MAIN_DEVICE
VAE_DEVICE = os.environ.get("JOSEON_VAE_DEVICE", "").strip() or MAIN_DEVICE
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
    if CPU_OFFLOAD:
        # 24GB GPU 1장에 올리기 위한 모듈 단위 오프로드.
        pipeline.enable_model_cpu_offload()
    # 상주 모드의 GPU 배치는 LoRA를 올린 뒤에 한다(_place_on_gpu).
    # 생성할 때마다 표준 오류에 찍히는 스텝 진행 막대를 끈다(요청 단위 기록을 남기지 않는다).
    pipeline.set_progress_bar_config(disable=True)
    return pipeline


def _place_on_gpu(pipeline) -> None:
    """상주 모드: 모듈을 GPU에 올려 두고 내리지 않는다. 생성마다 모델을 옮기는 시간이 없어진다.

    pipeline.to()를 쓰지 않고 모듈별로 옮긴다. 장치를 나눠 쓰면 diffusers의 pipeline.device가
    텍스트 인코더 쪽 장치를 돌려주므로(이름순으로 먼저 잡힌다) 원본 __call__은 쓸 수 없고,
    생성은 장치를 직접 지정하는 _edit_batch로만 한다.
    """
    pipeline.transformer.to(MAIN_DEVICE)
    pipeline.text_encoder.to(TEXT_ENCODER_DEVICE)
    pipeline.vae.to(VAE_DEVICE)


def _devices(pipeline) -> tuple:
    """(트랜스포머, 텍스트 인코더, VAE)가 계산하는 장치."""
    import torch

    if CPU_OFFLOAD:
        device = pipeline._execution_device      # 오프로드 훅이 쓸 때마다 이 장치로 옮긴다
        return device, device, device
    return (torch.device(MAIN_DEVICE), torch.device(TEXT_ENCODER_DEVICE),
            torch.device(VAE_DEVICE))


# 지금 돌고 있는 생성의 취소 확인 함수. GPU worker가 한 번에 한 생성만 돌리므로 하나면 된다.
_active_should_stop: ShouldStop | None = None


def _install_cancel_hooks(pipeline) -> None:
    """트랜스포머 블록마다 취소 여부를 확인한다.

    스텝 하나는 블록 수십 개를 차례로 통과하는 계산이다(3090 Ti에서 약 9초). 스텝 사이에서만
    확인하면 취소 뒤에도 그만큼 GPU가 묶이므로, 블록 경계에서 예외로 빠져나온다.
    """
    def check(module, args, kwargs=None):
        stop = _active_should_stop
        if stop is not None and stop():
            raise GenerationCancelled

    for block in pipeline.transformer.transformer_blocks:
        block.register_forward_pre_hook(check)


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
                    if not CPU_OFFLOAD:
                        _place_on_gpu(pipeline)
                    _install_cancel_hooks(pipeline)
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


# --------------------------------------------------------- 기본 경로: 한 번에 생성

def _round16(value: int) -> int:
    """모델이 받아들이는 16의 배수로 내린다. 그냥 넘기면 모델이 알아서 내리는데,
    출력 크기를 미리 알 수 없어 혼란스러우므로 여기서 맞춘다."""
    return max(16, (value // 16) * 16)


def compose_scene(face: Image.Image, costume: Image.Image,
                  background: Image.Image, prompt: str,
                  steps: int, guidance: float, seed: int,
                  should_stop: ShouldStop | None = None) -> Image.Image:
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
                 guidance=guidance, seed=seed, width=width, height=height,
                 should_stop=should_stop)


def _scene_size(background: Image.Image) -> tuple[int, int]:
    # 출력 크기는 배경 프리셋의 "비율"만 따르고 크기는 설정값을 쓴다. 프리셋 이미지를
    # 클로즈업으로 잘라 쓰면 원본이 작아지는데, 그 크기를 그대로 따라가면 출력이
    # 저해상도가 되어 출력 품질 검사에 걸린다. 실측상 생성 시간은 해상도에 거의
    # 비례하지 않으므로(0.55MP 51초 vs 2.41MP 65초) 크게 잡아도 손해가 없다.
    target_h = int(os.environ.get("JOSEON_OUTPUT_HEIGHT", 1440))
    return (_round16(int(target_h * background.width / background.height)),
            _round16(target_h))


def _edit(images: list[Image.Image], prompt: str, *, steps: int, guidance: float,
          seed: int, width: int, height: int,
          should_stop: ShouldStop | None = None) -> Image.Image:
    import torch

    global _active_should_stop

    if should_stop is not None and should_stop():
        raise GenerationCancelled
    pipeline = _lazy_pipeline.get(steps)
    if not CPU_OFFLOAD:
        # 상주 모드: 장치를 직접 지정하는 경로(_edit_batch)로 한 건을 만든다. 결과는 원본 호출과 같다
        # (batch_probe의 "1b" 측정에서 픽셀 차이 0).
        if guidance > 1.0:
            raise ValueError("상주 모드(JOSEON_CPU_OFFLOAD=0)는 CFG(guidance > 1)를 지원하지 않습니다")
        return _edit_batch([images], [prompt], steps=steps, seed=seed, width=width,
                           height=height, should_stop=should_stop)[0]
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

    if should_stop is not None:
        # 스텝이 끝날 때마다 취소 여부를 본다. 예외로 빠져나와 남은 스텝과 VAE 복호화를 건너뛴다.
        # 스텝 도중에는 트랜스포머 블록 훅(_install_cancel_hooks)이 같은 확인을 한다.
        def _on_step_end(pipe, step, timestep, callback_kwargs):
            if should_stop():
                raise GenerationCancelled
            return callback_kwargs

        kwargs["callback_on_step_end"] = _on_step_end

    _active_should_stop = should_stop
    try:
        output = pipeline(**kwargs)
    except GenerationCancelled:
        pipeline.maybe_free_model_hooks()   # 중단돼도 오프로드 상태를 원래대로 돌린다
        raise
    finally:
        _active_should_stop = None
    return output.images[0]


# --------------------------------------------------------- 배치: 여러 요청을 한 번에 생성

def release_gpu_cache() -> None:
    """배치 생성이 메모리 부족으로 실패한 뒤 남은 GPU 캐시를 비운다."""
    import gc

    import torch

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def batch_key(images: list[Image.Image], width: int, height: int) -> tuple:
    """같은 값이면 한 배치로 묶을 수 있다: 출력 크기와 입력 이미지들의 모델 내부 해상도.

    모델은 입력 이미지를 비율을 유지한 채 정해진 면적으로 줄여 쓰므로, 비율이 같으면(운영에서는
    배경·얼굴 크롭·의상 모두 3:4) 원본 픽셀 크기가 달라도 같은 키가 나온다.
    """
    from diffusers.pipelines.qwenimage import pipeline_qwenimage_edit_plus as qp

    return (width, height, tuple(
        qp.calculate_dimensions(qp.VAE_IMAGE_SIZE, image.width / image.height)
        for image in images))


def compose_scene_batch(items: list[tuple[Image.Image, Image.Image, Image.Image, str]], *,
                        steps: int, seed: int,
                        should_stop: ShouldStop | None = None) -> list[Image.Image]:
    """compose_scene 여러 건을 모델 한 번 호출로 처리한다. items = [(얼굴, 의상, 배경, 프롬프트), ...].

    모든 항목의 batch_key가 같아야 한다(호출 쪽에서 묶는다). CFG는 쓰지 않는다(guidance 1.0 전용).
    """
    width, height = _scene_size(items[0][2])
    return _edit_batch([[background, face, costume] for face, costume, background, _ in items],
                       [prompt for *_, prompt in items], steps=steps, seed=seed,
                       width=width, height=height, should_stop=should_stop)


def _edit_batch(image_sets: list[list[Image.Image]], prompts: list[str], *, steps: int,
                seed: int, width: int, height: int,
                should_stop: ShouldStop | None = None) -> list[Image.Image]:
    """_edit의 배치판. QwenImageEditPlusPipeline.__call__은 배치 2 이상을 거절하므로
    (diffusers 0.41.0.dev0 d30c748) 그 본문을 요청별 입력이 다른 경우에 맞게 옮겼다.

    요청마다 다른 것: 입력 이미지 3장, 프롬프트(→ 텍스트 임베딩, 길이가 다르면 마스크로 채움).
    요청마다 같은 것: 출력 크기, 입력 이미지의 모델 내부 해상도(batch_key), 스텝 수.
    초기 잡음은 요청마다 같은 시드로 따로 뽑으므로 단건(_edit)과 같은 값에서 출발한다.
    모듈 사용 순서(텍스트 인코더 → VAE → 트랜스포머 → VAE)는 원본과 같아 CPU 오프로드가
    배치당 한 바퀴만 돈다.
    """
    import torch
    from diffusers.pipelines.qwenimage import pipeline_qwenimage_edit_plus as qp

    global _active_should_stop

    pipe = _lazy_pipeline.get(steps)

    def check() -> None:
        if should_stop is not None and should_stop():
            raise GenerationCancelled

    check()
    _active_should_stop = should_stop
    try:
        with torch.no_grad():
            # 상주 모드에서 장치를 나눠 쓰면 텍스트 인코더·VAE가 트랜스포머와 다른 GPU에 있다.
            # 각 모듈이 있는 장치에서 계산하고 결과만 트랜스포머 쪽으로 옮긴다.
            device, text_device, vae_device = _devices(pipe)
            multiple = pipe.vae_scale_factor * 2
            width, height = width // multiple * multiple, height // multiple * multiple

            # 1) 요청별 텍스트 임베딩(프롬프트 + 축소한 입력 이미지)
            embeds, masks, vae_sets, vae_sizes = [], [], [], None
            for images, prompt in zip(image_sets, prompts):
                condition, vae_images, sizes = [], [], []
                for image in images:
                    image = image.convert("RGB")
                    ratio = image.width / image.height
                    cond_w, cond_h = qp.calculate_dimensions(qp.CONDITION_IMAGE_SIZE, ratio)
                    vae_w, vae_h = qp.calculate_dimensions(qp.VAE_IMAGE_SIZE, ratio)
                    condition.append(pipe.image_processor.resize(image, cond_h, cond_w))
                    vae_images.append(
                        pipe.image_processor.preprocess(image, vae_h, vae_w).unsqueeze(2))
                    sizes.append((vae_w, vae_h))
                if vae_sizes is None:
                    vae_sizes = sizes
                elif sizes != vae_sizes:
                    raise ValueError("배치 안의 입력 해상도가 서로 다릅니다(batch_key로 묶을 것)")
                embed, mask = pipe.encode_prompt(image=condition, prompt=prompt,
                                                 device=text_device)
                embed = embed.to(device)
                embeds.append(embed[0])
                masks.append(mask[0].to(device) if mask is not None else torch.ones(
                    embed.shape[1], dtype=torch.long, device=device))
                vae_sets.append(vae_images)
                check()
            longest = max(e.shape[0] for e in embeds)
            prompt_embeds = torch.stack([
                torch.cat([e, e.new_zeros(longest - e.shape[0], e.shape[1])]) for e in embeds])
            prompt_mask = torch.stack([
                torch.cat([m, m.new_zeros(longest - m.shape[0])]) for m in masks])
            if prompt_mask.all():
                prompt_mask = None

            # 2) 요청별 초기 잡음과 입력 이미지 잠재값
            channels = pipe.transformer.config.in_channels // 4
            latents, image_latents = [], []
            for vae_images in vae_sets:
                noise, encoded = pipe.prepare_latents(
                    vae_images, 1, channels, height, width, prompt_embeds.dtype, vae_device,
                    torch.Generator(device="cpu").manual_seed(seed), None)
                latents.append(noise.to(device))
                image_latents.append(encoded.to(device))
                check()
            latents, image_latents = torch.cat(latents), torch.cat(image_latents)
            batch = latents.shape[0]
            down = pipe.vae_scale_factor * 2
            img_shapes = [[(1, height // down, width // down),
                           *[(1, vae_h // down, vae_w // down) for vae_w, vae_h in vae_sizes]]
                          ] * batch

            # 3) 스텝 일정(원본과 같은 계산)
            config = pipe.scheduler.config
            timesteps, _ = qp.retrieve_timesteps(
                pipe.scheduler, steps, device, sigmas=np.linspace(1.0, 1 / steps, steps),
                mu=qp.calculate_shift(
                    latents.shape[1], config.get("base_image_seq_len", 256),
                    config.get("max_image_seq_len", 4096), config.get("base_shift", 0.5),
                    config.get("max_shift", 1.15)))
            if pipe.transformer.config.guidance_embeds:
                raise ValueError("guidance 임베딩을 쓰는 모델은 배치 경로를 지원하지 않습니다")
            pipe.scheduler.set_begin_index(0)

            # 4) 잡음 제거
            for t in timesteps:
                check()
                model_input = torch.cat([latents, image_latents], dim=1)
                timestep = t.expand(batch).to(latents.dtype)
                with pipe.transformer.cache_context("cond"):
                    noise_pred = pipe.transformer(
                        hidden_states=model_input, timestep=timestep / 1000, guidance=None,
                        encoder_hidden_states_mask=prompt_mask,
                        encoder_hidden_states=prompt_embeds, img_shapes=img_shapes,
                        attention_kwargs={}, return_dict=False)[0]
                noise_pred = noise_pred[:, : latents.size(1)]
                latents = pipe.scheduler.step(noise_pred, t, latents, return_dict=False)[0]
            check()

            # 5) 복호화. 메모리를 아끼려고 한 장씩 한다.
            latents = pipe._unpack_latents(latents, height, width, pipe.vae_scale_factor)
            latents = latents.to(device=vae_device, dtype=pipe.vae.dtype)
            z_dim = pipe.vae.config.z_dim
            mean = torch.tensor(pipe.vae.config.latents_mean).view(1, z_dim, 1, 1, 1).to(
                latents.device, latents.dtype)
            std = 1.0 / torch.tensor(pipe.vae.config.latents_std).view(1, z_dim, 1, 1, 1).to(
                latents.device, latents.dtype)
            latents = latents / std + mean
            results = []
            for index in range(batch):
                check()
                decoded = pipe.vae.decode(latents[index:index + 1], return_dict=False)[0][:, :, 0]
                results.extend(pipe.image_processor.postprocess(decoded, output_type="pil"))
            return results
    finally:
        _active_should_stop = None
        pipe.maybe_free_model_hooks()


# ------------------------------------------- 대안 경로: 의상만 먼저 생성 후 배경 합성

def wear_costume(face: Image.Image, costume: Image.Image, prompt: str,
                 steps: int, guidance: float, seed: int,
                 should_stop: ShouldStop | None = None) -> Image.Image:
    """배경 없이 의상만 입힌다. composite·twopass 경로의 1단계다.

    입력 순서 [얼굴, 의상]은 실험으로 정했다. 의상을 뒤에 둬서 프리셋 충실도를
    높인다.
    """
    return _edit([face, costume], prompt, steps=steps, guidance=guidance,
                 seed=seed, width=STAGE1_WIDTH, height=STAGE1_HEIGHT, should_stop=should_stop)


def place_in_scene(person: Image.Image, background: Image.Image, prompt: str,
                   steps: int, guidance: float, seed: int,
                   should_stop: ShouldStop | None = None) -> Image.Image:
    """1단계 인물을 모델로 배경에 넣는다. twopass 경로의 2단계다.

    코드 합성(place_on_background)은 배경을 픽셀 그대로 지키지만 조명이 어긋나
    오려 붙인 티가 난다. 여기서는 모델이 인물을 장면 조명 아래 다시 그린다.
    얼굴과 의상이 이미 한 장에 정해져 있어서, compose처럼 세 장을 한꺼번에 주는
    것보다 모델이 신경 쓸 것이 적다.
    """
    width, height = _scene_size(background)
    # 입력 순서 [배경, 인물]은 프롬프트의 image 1/2 번호와 일치해야 한다.
    return _edit([background, person], prompt, steps=steps, guidance=guidance,
                 seed=seed, width=width, height=height, should_stop=should_stop)


def restyle(image: Image.Image, prompt: str, steps: int, guidance: float, seed: int,
            should_stop: ShouldStop | None = None) -> Image.Image:
    """완성된 장면 한 장의 화풍만 바꾼다. 실사가 아닌 화풍의 2단계다(Preset.restyle_prompt).

    입력이 한 장이라 compose(세 장)보다 빠르다(H200에서 약 4초).
    """
    width, height = image.size
    return _edit([image], prompt, steps=steps, guidance=guidance, seed=seed,
                 width=width, height=height, should_stop=should_stop)


def place_on_background(person: Image.Image, place: Image.Image, *,
                        person_height: float, ground_y: float, center_x: float,
                        match: float, shadow_angle: float,
                        shadow: bool = True) -> Image.Image:
    """인물의 배경을 제거해 배경 프리셋 위에 얹는다.

    composite.py와 동일하되 파일을 거치지 않는다. 배경을 모델이 다시 그리지 않으므로
    배경 프리셋의 색·디테일이 픽셀 그대로 유지된다.
    """
    from ..utils import composite as cp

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
