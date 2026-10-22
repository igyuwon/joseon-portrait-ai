"""Stage 0 실험: 운영 파이프라인에 넣기 전에 편집 모델로 입력 사진의 액세서리를 지운다.

image 2에서 무언가를 "빼는" 전처리(타원 마스크·타이트 크롭)는 모자와 함께 정체성·구도까지
빼 버렸다(outputs/prompt_faceonly). 대신 Qwen-Image-Edit의 본업인 단일 이미지 편집으로
"모자 없는 자연스러운 사진"을 만들어 그대로 넣는다.

    CUDA_VISIBLE_DEVICES=1 ../.venv/bin/python scripts/stage0_probe.py --seeds 7,11

운영 경로와 같은 2.2배 얼굴 크롭을 먼저 하고(모델이 볼 영역만 편집), 896×1152로 맞춰
편집한다. 결과는 outputs/stage0/{face}_s{seed}.png 에 저장하고, 원본 크롭과 나란히 비교
시트를 만든다.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

OUT = ROOT / "outputs" / "stage0"
FACES = {
    "selfie": ROOT / "tests" / "fixtures" / "selfie.jpg",
    "won": ROOT / "assets" / "won.jpeg",
}
# 운영에서는 사진마다 무엇이 있는지 모르므로 한 문장으로 전부 다룬다. 편집 지시에서는
# 지울 물건의 이름을 부르는 것이 정상 용법이다(compose 프롬프트의 원칙 1과 다른 상황).
# "그 외는 그대로"를 길게 적어 얼굴·옷·배경이 바뀌지 않게 잡는다.
EDIT_PROMPT = (
    "Remove any hat, cap, headband, sunglasses and earphones this person is wearing, "
    "and show their natural hair and bare ears instead. Everything else stays exactly "
    "as it is: the same face with the same features and expression, the same skin, "
    "the same clothes, the same pose, the same lighting and the same background."
)
W, H = 896, 1152


def _face_box(image: Image.Image):
    import cv2
    import numpy as np

    from app.services.input_quality import _detect_faces

    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    boxes = _detect_faces(gray)
    return max(boxes, key=lambda b: b[2] * b[3])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", default="7,11")
    parser.add_argument("--faces", default="selfie,won")
    args = parser.parse_args()

    from app.services import pipeline

    OUT.mkdir(parents=True, exist_ok=True)
    seeds = [int(s) for s in args.seeds.split(",")]
    tiles = []
    for name in args.faces.split(","):
        img = Image.open(FACES[name]).convert("RGB")
        crop = pipeline.face_crop(img, _face_box(img)).resize((W, H), Image.LANCZOS)
        crop.save(OUT / f"{name}_crop.png")
        tiles.append((f"{name} 원본 크롭", crop))
        for seed in seeds:
            t0 = time.monotonic()
            edited = pipeline._edit([crop], EDIT_PROMPT, steps=4, guidance=1.0,
                                    seed=seed, width=W, height=H)
            edited.save(OUT / f"{name}_s{seed}.png")
            print(f"{name} seed {seed}: {time.monotonic() - t0:.1f}s", flush=True)
            tiles.append((f"{name} 편집 s{seed}", edited))

    tw, th = 360, 463
    sheet = Image.new("RGB", (tw * len(tiles), th + 22), "white")
    d = ImageDraw.Draw(sheet)
    for i, (label, im) in enumerate(tiles):
        sheet.paste(im.resize((tw, th)), (i * tw, 22))
        d.text((i * tw + 4, 4), label, fill="black")
    sheet.save(OUT / "edits_compare.png")
    print("시트:", OUT / "edits_compare.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
