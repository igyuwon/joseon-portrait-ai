"""실제 합성 파이프라인.

가이드 §3의 "어떤 모델이 3장 이미지와 프롬프트를 한 번에 안정적으로 처리하는지는
PoC로 검증해야 한다"에 대한 현재 답이다. 상위 폴더(synthetic/)에서 수백 회 생성하며
검증한 구성을 그대로 옮겼다.

세 단계로 나눈 이유
-------------------
한 번에 [얼굴 + 의상 + 배경]을 모두 모델에 주면, 모델이 요청하지 않은 영역까지
"다시 그리면서" 매번 뭔가를 망가뜨렸다.

  - 배경을 그대로 두라고 해도 바닥을 재구성해 인물 발밑에 회색 판이 생겼다
  - 인물이 화면의 1/3로 줄어들어 배경 위에 떠 보였다
  - 배경을 함께 넣으면 모자(익선관·갓)가 흔들렸고, 프롬프트로 막으려 할수록 나빠졌다
  - 얼굴을 보존하라고 해도 이목구비가 조금씩 달라졌다

그래서 **보존이 중요한 것은 코드가 픽셀로 처리**한다.

  1단계 (모델)  [얼굴, 의상] → 무채색 배경에 의상을 입은 인물
  2단계 (코드)  원본 얼굴을 1단계 결과에 직접 합성  (정체성 100% 보존)
  3단계 (코드)  배경 제거 후 배경 프리셋에 합성      (배경 100% 보존)

부수 효과로 연산이 크게 줄었다. 배경이 몇 종이든 모델 호출은 조합당 1회뿐이다.

알고리즘은 상위 폴더의 face_swap.py / composite.py에서 가져오되, 여기서는 **파일을
거치지 않고 메모리에서만** 처리한다. 가이드 §8-5(원본·결과를 디스크에 저장하지
않음) 때문이다.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

# 상위 폴더의 검증된 구현을 재사용한다. 알고리즘을 복제하면 양쪽이 갈라지므로
# 저수준 헬퍼만 가져다 쓰고, 조립(파일 입출력 없이)만 여기서 한다.
SYNTHETIC_DIR = Path(os.environ.get(
    "JOSEON_SYNTHETIC_DIR",
    Path(__file__).resolve().parents[3]))
if str(SYNTHETIC_DIR) not in sys.path:
    sys.path.insert(0, str(SYNTHETIC_DIR))

MODEL_ID = os.environ.get("JOSEON_MODEL_ID", "black-forest-labs/FLUX.2-klein-9B")

# 1단계 생성 해상도. 상위 폴더 실험에서 고정한 값이다. 명시하지 않으면 파이프라인이
# 입력 얼굴 사진 해상도를 따라가 저해상도로 생성된다.
STAGE1_WIDTH = 896
STAGE1_HEIGHT = 1152


class _Lazy:
    """모델을 첫 호출에서 한 번만 적재한다. 적재는 수십 초가 걸린다."""

    def __init__(self) -> None:
        self._pipeline = None
        self._lock = threading.Lock()

    def get(self):
        if self._pipeline is None:
            with self._lock:
                if self._pipeline is None:
                    import torch
                    from diffusers import Flux2KleinPipeline

                    pipeline = Flux2KleinPipeline.from_pretrained(
                        MODEL_ID, torch_dtype=torch.bfloat16)
                    # 24GB GPU 1장에 올리기 위한 모듈 단위 오프로드.
                    pipeline.enable_model_cpu_offload()
                    self._pipeline = pipeline
        return self._pipeline


_lazy_pipeline = _Lazy()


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
    import torch

    pipeline = _lazy_pipeline.get()
    width = _round16(background.width)
    height = _round16(background.height)

    # 입력 순서는 결과에 거의 영향이 없었다(세 가지 순서를 비교). 의상 충실도를
    # 조금이라도 높이려고 의상을 맨 뒤에 둔다 — klein은 뒤쪽 이미지가 더 세게
    # 반영된다.
    output = pipeline(
        image=[background.convert("RGB"), face.convert("RGB"),
               costume.convert("RGB")],
        prompt=prompt,
        num_inference_steps=steps,
        guidance_scale=guidance,
        height=height,
        width=width,
        generator=torch.Generator(device="cpu").manual_seed(seed),
    )
    return output.images[0]


# ------------------------------------------------- 대안 경로: 의상만 생성 후 코드 합성

def wear_costume(face: Image.Image, costume: Image.Image, prompt: str,
                 steps: int, guidance: float, seed: int) -> Image.Image:
    """배경 없이 의상만 입힌다.

    입력 순서 [얼굴, 의상]은 실험으로 정했다. klein은 뒤에 오는 이미지가 더 세게
    반영되므로, 의상을 뒤에 둬서 프리셋 충실도를 높인다.
    """
    import torch

    pipeline = _lazy_pipeline.get()
    output = pipeline(
        image=[face.convert("RGB"), costume.convert("RGB")],
        prompt=prompt,
        num_inference_steps=steps,
        guidance_scale=guidance,
        height=STAGE1_HEIGHT,
        width=STAGE1_WIDTH,
        generator=torch.Generator(device="cpu").manual_seed(seed),
    )
    return output.images[0]


# --------------------------------------------------------------------- 2단계

def swap_face(source: Image.Image, target: Image.Image,
              feather: float = 0.06, shrink: float = 0.98,
              top_trim: float = 0.30) -> Image.Image:
    """원본 얼굴을 생성 결과에 합성한다. 실패하면 target을 그대로 돌려준다.

    face_swap.py의 알고리즘과 동일하되 파일을 거치지 않는다. 얼굴 검출에 실패해도
    예외를 올리지 않는다 — 얼굴 교체는 품질 향상이지 생성 성공 조건이 아니며,
    여기서 중단하면 멀쩡한 결과를 버리게 된다. 정체성 미달은 출력 품질 검사가
    따로 판정한다.
    """
    import face_swap as fs

    src_bgr = cv2.cvtColor(np.asarray(source.convert("RGB")), cv2.COLOR_RGB2BGR)
    dst_bgr = cv2.cvtColor(np.asarray(target.convert("RGB")), cv2.COLOR_RGB2BGR)

    src_lm = fs._landmarks(src_bgr)
    dst_lm = fs._landmarks(dst_bgr)
    if src_lm is None or dst_lm is None:
        return target

    idx = [fs.LEFT_EYE, fs.RIGHT_EYE, fs.MOUTH]
    matrix = fs._similarity_transform(src_lm[idx], dst_lm[idx])
    if matrix is None:
        return target

    h, w = dst_bgr.shape[:2]
    warped = cv2.warpAffine(src_bgr, matrix, (w, h), flags=cv2.INTER_LANCZOS4,
                            borderMode=cv2.BORDER_REFLECT)

    hull = cv2.convexHull(dst_lm[fs.FACE_OVAL].astype(np.int32))
    center = hull.mean(axis=0).reshape(1, 1, 2)
    hull = ((hull - center) * shrink + center).astype(np.int32)

    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillConvexPoly(mask, hull, 255)

    # 원본 사진의 앞머리가 이마로 끌려와 검은 얼룩이 되는 것을 막는다. 윤곽(shrink)은
    # 건드리지 않는다 — 줄이면 턱선·볼이 빠져 얼굴형을 잃는다.
    if top_trim > 0:
        y_top, y_bottom = hull[:, 0, 1].min(), hull[:, 0, 1].max()
        mask[:int(y_top + (y_bottom - y_top) * top_trim)] = 0

    size = int(np.sqrt(max(cv2.contourArea(hull), 1.0)))
    kernel = max(3, int(size * feather) | 1)
    mask = cv2.GaussianBlur(mask, (kernel, kernel), 0)

    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        return target
    cx, cy = int(xs.mean()), int(ys.mean())
    try:
        blended = cv2.seamlessClone(warped, dst_bgr, mask, (int(cx), int(cy)),
                                    cv2.NORMAL_CLONE)
    except cv2.error:
        # 마스크가 이미지 경계를 벗어나면 seamlessClone이 실패한다.
        return target
    return Image.fromarray(cv2.cvtColor(blended, cv2.COLOR_BGR2RGB))


# --------------------------------------------------------------------- 3단계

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
